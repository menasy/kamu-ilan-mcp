"""The first-use setup: one short form where the client shows forms, else one chat list.

The form's answers are saved through the server's own profile and goal tools, so
nothing is validated twice. The free text of the last field is never read for
meaning: it goes back to the assistant as the user's own words.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from difflib import get_close_matches
from typing import Any, Literal

import anyio
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp_types import (
    CallToolResult,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
    TextContent,
)
from pydantic import BaseModel

from .faculty import normalise
from .models import CodeBook, Goal, Profile, refuse_national_id
from .render import describe_filter, describe_profile
from .sanitize import short, undelimited
from .store import Store
from .text import fold, programmes_in

log = logging.getLogger(__name__)

FORM_WAIT_SECONDS = 300.0  # clients give the person about four minutes
MAX_NOTES = 1_000
_KEY = "setup"  # names our question in the input-required round trip
_ROUND_TRIP = "2026-07-28"  # from this revision on the server asks in its result

GENERAL_CONDITIONS = [
    "T.C. vatandaşıyım",
    "Kamu haklarından mahrum değilim",
    "Engel bir mahkûmiyetim yok",
    "Emekli veya yaşlılık aylığı almıyorum",
    "Son bir yılda 4/B sözleşmem feshedilmedi",
]

_LEVELS = {
    "ilkokul": "İlkokul",
    "ortaokul": "Ortaokul",
    "lise": "Lise",
    "onlisans": "Ön lisans",
    "lisans": "Lisans",
    "yuksek_lisans": "Yüksek lisans",
    "doktora": "Doktora",
}
_NO_SCORE = "yok"
_KPSS_TYPES = {
    "P3": "P3 (lisans)",
    "P93": "P93 (ön lisans)",
    "P94": "P94 (lise)",
    _NO_SCORE: "KPSS puanım yok",
}
_PERSONS: dict[str, tuple[str, str, str | None]] = {  # title, gender, military
    "female": ("Kadın", "female", None),
    "male_completed": ("Erkek, askerlik yapıldı", "male", "completed"),
    "male_exempt": ("Erkek, askerlikten muaf", "male", "exempt"),
    "male_postponed": ("Erkek, tecilli", "male", "postponed"),
    "male_not_completed": ("Erkek, askerlik yapılmadı", "male", "not_completed"),
}
_NOTES_LABEL = (
    "Eklemek istedikleriniz (ör. ehliyet, deneyim, yabancı dil, sertifika, nitelik kodu, "
    "istemediğiniz işler). Yazmadığınız belge, ehliyet ve deneyim sizde yok sayılır"
)
_FACT_TYPE, _FACT_SCORE = "KPSS puan türü", "KPSS puanı"
_FACT_DEPARTMENT = "Mezun olunan bölüm"

_MESSAGE = (
    "İlanları size göre süzebilmek için birkaç bilgi. Hepsi isteğe bağlıdır; boş bıraktığınız "
    "alan söylenmemiş sayılır. T.C. kimlik numarası, telefon, e-posta veya okul adı yazmayın. "
    "Gönderdiğinizde bilgiler bu bilgisayara kaydedilir."
)

_QUESTIONS = [
    "Öğrenim düzeyiniz",
    "Mezun olduğunuz bölüm",
    "Fakülteniz (isteğe bağlı; aynı bölüm farklı fakültelerde olabilir, ör. Uygulamalı "
    "Bilimler, İktisadi ve İdari Bilimler)",
    "KPSS puan türünüz (lisans P3, ön lisans P93, lise P94 veya KPSS puanım yok)",
    "KPSS puanınız",
    "Doğum tarihiniz",
    "Cinsiyetiniz; erkekseniz askerlik durumunuz",
    "Çalışmak istediğiniz iller",
    "Aradığınız iş (boşsa bölümünüze göre aranır)",
    f"Şu genel şartların hepsini sağlıyor musunuz: {'; '.join(GENERAL_CONDITIONS)}?",
    _NOTES_LABEL,
]

SaveProfile = Callable[[dict[str, Any]], tuple[list[str], str | None]]  # changes, note
SaveGoal = Callable[[str, list[dict[str, Any]]], str]  # name, filters -> description


class SetupOut(BaseModel):
    form: Literal["saved", "chat", "declined"]
    message: str = ""  # everything in the text: some clients show the model only this object
    notes_text: str = ""  # the user's words from the last field


def _reply(text: str, out: SetupOut) -> CallToolResult:
    out.message = text
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=out.model_dump(mode="json"),
    )


def _saved_answers(profile: Profile, goals: Sequence[Goal]) -> list[str]:
    """What is already known for each of the eleven questions; "" where nothing is."""
    filters = [f for goal in goals for f in goal.filters if f.active]

    def wanted(name: str) -> list[str]:
        return [v for f in filters if f.field == name and f.effect != "exclude" for v in f.values]

    def joined(values: Sequence[str]) -> str:
        return ", ".join(dict.fromkeys(short(v, 80) for v in values if v))

    facts = profile.facts
    departments = [e.department for e in profile.educations if e.department]
    kpss_type = [k.type for k in profile.kpss] or [facts.get(_FACT_TYPE, "")]
    score = [f"{k.score:g}" for k in profile.kpss] or [facts.get(_FACT_SCORE, "")]
    military = profile.military_status
    person = next(
        (
            title
            for title, gender, status in _PERSONS.values()
            if gender == profile.gender and status in (None, military)
        ),
        "Erkek (askerlik durumu eksik)" if profile.gender == "male" else "",
    )
    born, confirmed = profile.birth_date, profile.general_conditions_confirmed_on
    # Everything saved that has no question of its own answers the last one.
    rest = profile.model_copy(
        update={
            "educations": [],
            "kpss": [],
            "kpss_none": False,
            "birth_date": None,
            "gender": None,
            "military_status": None,
            "general_conditions_confirmed_on": None,
            "facts": {
                k: v
                for k, v in facts.items()
                if k not in (_FACT_TYPE, _FACT_SCORE, _FACT_DEPARTMENT)
            },
        }
    )
    unwanted = [describe_filter(f) for f in filters if f.effect == "exclude"]
    return [
        joined([_LEVELS.get(e.level.value, e.level.value) for e in profile.educations]),
        joined(departments or [facts.get(_FACT_DEPARTMENT, "")]),
        joined([e.faculty for e in profile.educations if e.faculty]),
        _KPSS_TYPES[_NO_SCORE] if profile.kpss_none else joined(kpss_type),
        "puanı yok" if profile.kpss_none else joined(score),
        f"{born:%d.%m.%Y}" if born else "",
        person,
        joined(wanted("province")),
        joined(wanted("occupation")),
        f"onaylandı ({confirmed:%d.%m.%Y})" if confirmed else "",
        "; ".join([*describe_profile(rest), *unwanted]),
    ]


def _chat(lead: str = "", saved: Sequence[str] = ()) -> CallToolResult:
    """The eleven questions; with ``saved`` answers, each says what is known or missing."""
    questions = list(_QUESTIONS)
    ask = "Kurulum için şu soruları tek mesajda, numaralı liste olarak sorun."
    if any(saved):
        questions = [
            f"{q} — kayıtlı: {answer}"
            if answer
            else f"{q} — boş; yeniden sormayın"
            if q == _QUESTIONS[2]  # optional: a blank one is an answer
            else f"{q} (eksik)"
            for q, answer in zip(questions, saved, strict=True)
        ]
        ask = (
            "Tek mesajda numaralı liste gösterin. Yalnız eksik olanları sorun; kayıtlıları "
            "yanlarında gösterip değişen var mı diye bir kez sorun, yeniden yazdırmayın."
        )
    lines = [
        lead,
        f"{ask} Hepsi isteğe bağlıdır; T.C. kimlik numarası, telefon veya okul adı istemeyin.",
        *[f"{n}. {question}" for n, question in enumerate(questions, 1)],
        "Cevaptan anladıklarınızı gösterin; kullanıcı onaylayınca kamu_update_profile ve "
        "kamu_save_goal ile kaydedin. Kullanıcı istemezse profilsiz de arama yapılır.",
    ]
    return _reply("\n".join(x for x in lines if x), SetupOut(form="chat"))


def _declined() -> CallToolResult:
    text = (
        "Kullanıcı formu reddetti; kendiliğinizden tekrar sormayın. Profilsiz de arama yapılır; "
        "kullanıcı kendisi anlatırsa onayıyla kaydedin, soruları sonradan isterse kamu_setup'ı "
        "yeniden çağırın."
    )
    return _reply(text, SetupOut(form="declined"))


def _shows_forms(ctx: Context) -> bool:
    capabilities = ctx.client_capabilities
    found = capabilities.elicitation if capabilities else None
    # A bare {} means forms; a client that names only links does not show them.
    return found is not None and (found.form is not None or found.url is None)


def _schema(profile: Profile) -> dict[str, Any]:
    """A flat object of primitive fields, nothing required, saved values as defaults."""

    def field_(title: str, default: object = None, **extra: Any) -> dict[str, Any]:
        found = {"type": "string", "title": title, **extra}
        if default not in (None, ""):
            found["default"] = default
        return found

    def choices(titles: dict[str, str]) -> list[dict[str, str]]:
        return [{"const": value, "title": title} for value, title in titles.items()]

    order = list(_LEVELS)
    own = [e for e in profile.educations if e.level.value in order]
    top = max(own, key=lambda e: order.index(e.level.value), default=None)
    kpss = next((k for k in profile.kpss if k.type in _KPSS_TYPES), None)
    person = next(
        (
            key
            for key, (_, gender, military) in _PERSONS.items()
            if gender == profile.gender and military in (None, profile.military_status)
        ),
        None,
    )
    born = profile.birth_date
    properties = {
        "education_level": field_(_QUESTIONS[0], top and top.level.value, oneOf=choices(_LEVELS)),
        "department": field_(_QUESTIONS[1], top and top.department),
        "faculty": field_(_QUESTIONS[2], top and top.faculty),
        "kpss_type": field_(
            "KPSS puan türünüz",
            _NO_SCORE if profile.kpss_none else kpss and kpss.type,
            oneOf=choices(_KPSS_TYPES),
        ),
        "kpss_score": field_(_QUESTIONS[4], kpss and kpss.score)
        | {"type": "number", "minimum": 0, "maximum": 100},
        "birth_date": field_(_QUESTIONS[5], born and born.isoformat(), format="date"),
        "gender_military": field_(
            _QUESTIONS[6], person, oneOf=choices({k: v[0] for k, v in _PERSONS.items()})
        ),
        "provinces": field_(_QUESTIONS[7], description="Birden çok ili virgülle ayırın."),
        "job": field_(_QUESTIONS[8]),
        "general_conditions": {
            "type": "boolean",
            "title": "Genel şartların hepsini sağlıyorum",
            "description": "; ".join(GENERAL_CONDITIONS) + ".",
        }
        | ({"default": True} if profile.general_conditions_confirmed_on else {}),
        "notes": field_(_NOTES_LABEL, maxLength=MAX_NOTES),
    }
    return {"type": "object", "properties": properties}


def _programme_names(book: CodeBook, level: str) -> list[str]:
    wanted = {level} if level in ("onlisans", "lisans") else {"onlisans", "lisans"}
    names = [n for c in book.codes.values() if c.level in wanted for n in programmes_in(c.text)]
    return list(dict.fromkeys(names))


@dataclass
class _Answers:
    """Saves one submitted form field by field, so that one bad value loses no other."""

    content: dict[str, Any]
    profile: Profile
    save_profile: SaveProfile
    check_text: Callable[[str], str]
    saved: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)

    def text(self, name: str) -> str:
        value = self.content.get(name)
        return "" if value is None else str(value).strip()

    def checked(self, label: str, value: str) -> str:
        """The value, or nothing and the reason when it must not be kept."""
        try:
            return self.check_text(value)
        except ToolError as error:
            self.rejected.append(f"{label}: {error}")
            return ""

    def save(self, label: str, changes: dict[str, Any]) -> None:
        facts = changes.get("facts")
        if facts is not None:  # an empty value deletes: only what is there
            changes["facts"] = {k: v for k, v in facts.items() if v or k in self.profile.facts}
            if not changes["facts"]:
                del changes["facts"]
        if not changes:
            return
        try:
            lines, note = self.save_profile(changes)
        except ToolError as error:
            self.rejected.append(f"{label}: {error}")
            return
        self.saved += lines
        if note and note not in self.notes:
            self.notes.append(note)

    def education(self) -> str:
        """Saves level and department; returns the department that was kept."""
        level = self.text("education_level")
        department = self.checked("Bölüm", self.text("department"))
        if level and level not in _LEVELS:
            self.rejected.append("Öğrenim düzeyi: listedeki seçeneklerden biri değil.")
            level = ""
        own = [e.model_dump(mode="json") for e in self.profile.educations]
        same = fold(department)
        if level:
            matching = [
                e
                for e in own
                if e["level"] == level
                and (not department or not e["department"] or fold(e["department"]) == same)
            ]
            if not matching:
                own.append({"level": level, "department": department or None})
                if any(e["level"] == level for e in own[:-1]):
                    self.notes.append(
                        "Aynı düzeyde başka bölümlü bir diploma kayıtlıydı; ikisi de duruyor. "
                        "Eskisi yanlışsa söyleyin."
                    )
            elif department and not matching[0]["department"]:
                matching[0]["department"] = department
        elif department and not any(fold(e["department"] or "") == same for e in own):
            if len(own) == 1 and not own[0]["department"]:
                own[0]["department"] = department
            else:
                self.notes.append(
                    "Bölümün hangi öğrenim düzeyine ait olduğu yazılmadı; öğrenim düzeyini sorun."
                )
                self.save("Bölüm", {"facts": {_FACT_DEPARTMENT: department}})
                return department
        self.faculty(own, level, department)
        if own != [e.model_dump(mode="json") for e in self.profile.educations]:
            done = {"facts": {_FACT_DEPARTMENT: ""}} if department else {}
            self.save("Öğrenim", {"educations": own} | done)
        return department

    def faculty(self, own: list[dict[str, Any]], level: str, department: str) -> None:
        """Puts the faculty on the diploma the form speaks of."""
        written = self.checked("Fakülte", self.text("faculty"))
        if not written:
            return
        name = normalise(written)
        if name is None:
            self.rejected.append("Fakülte: hangi fakülte olduğu anlaşılamadı; tam adını sorun.")
            return
        found = [
            e
            for e in own
            if (not level or e["level"] == level)
            and (not department or fold(e["department"] or "") == fold(department))
        ]
        if len(found) != 1:
            self.notes.append("Fakültenin hangi diplomaya ait olduğu belli değil; sorun.")
            return
        found[0]["faculty"] = name

    def kpss(self) -> None:
        kind, written = self.text("kpss_type"), self.text("kpss_score")
        score = None
        if kind and kind not in _KPSS_TYPES:
            self.rejected.append("KPSS puan türü: listedeki seçeneklerden biri değil.")
            kind = ""
        if written:
            try:
                score = float(written.replace(",", "."))
            except ValueError:
                score = -1.0
            if not 0 <= score <= 100:
                self.rejected.append("KPSS puanı: 0 ile 100 arasında bir sayı değil.")
                return
        saved = [k.model_dump(mode="json") for k in self.profile.kpss]
        if kind == _NO_SCORE:
            if score is not None:
                self.rejected.append(
                    "KPSS: hem “puanım yok” hem puan yazılmış; ikisini de almadım."
                )
            elif saved:
                self.notes.append("Kayıtlı KPSS puanınız duruyor; silinsin isterseniz söyleyin.")
            elif not self.profile.kpss_none:
                self.save("KPSS", {"kpss": [], "facts": {_FACT_TYPE: "", _FACT_SCORE: ""}})
        elif kind and score is not None:
            if any(k["type"] == kind and k["score"] == score for k in saved):
                return
            undated = next((k for k in saved if k["type"] == kind and k["year"] is None), None)
            if undated:
                undated["score"] = score
            else:
                saved.append({"type": kind, "score": score})
            self.save("KPSS", {"kpss": saved, "facts": {_FACT_TYPE: "", _FACT_SCORE: ""}})
        elif kind:
            if not any(k["type"] == kind for k in saved):
                self.notes.append(f"KPSS puanınızı yazmadınız ({kind}); puanı sorun.")
                self.save("KPSS", {"facts": {_FACT_TYPE: kind}})
        elif score is not None and not any(k["score"] == score for k in saved):
            self.notes.append("KPSS puan türünüzü yazmadınız (P3, P93 veya P94); türünü sorun.")
            self.save("KPSS", {"facts": {_FACT_SCORE: f"{score:g}"}})

    def birth_date(self) -> None:
        written = self.text("birth_date")
        if not written:
            return
        for form in ("%Y-%m-%d", "%d.%m.%Y"):
            try:
                born: date = datetime.strptime(written, form).date()
            except ValueError:
                continue
            if born != self.profile.birth_date:
                self.save("Doğum tarihi", {"birth_date": born.isoformat()})
            return
        self.rejected.append("Doğum tarihi: geçerli bir tarih değil (örnek: 1998-05-04).")

    def person(self) -> None:
        key = self.text("gender_military")
        if not key:
            return
        if key not in _PERSONS:
            self.rejected.append("Cinsiyet ve askerlik: listedeki seçeneklerden biri değil.")
            return
        _, gender, military = _PERSONS[key]
        changes = {"gender": gender} | ({"military_status": military} if military else {})
        self.save("Cinsiyet ve askerlik", changes)

    def general_conditions(self) -> None:
        ticked = self.content.get("general_conditions") is True
        if ticked and not self.profile.general_conditions_confirmed_on:
            self.save("Genel şartlar", {"general_conditions_confirmed": True})

    def words(self) -> str:
        """The free text as written, unless it may not be kept."""
        written = undelimited(self.text("notes")).strip()
        if len(written) > MAX_NOTES:
            self.rejected.append(
                "Eklemek istedikleriniz: 1.000 karakterden uzun; kısaltıp sohbette yazın."
            )
            return ""
        try:
            refuse_national_id(written)  # not check_text: this field may be longer
        except ValueError as error:
            self.rejected.append(f"Eklemek istedikleriniz: {error}")
            return ""
        return written


@dataclass
class SetupTarget:
    """Whose setup it is, and how to save for them."""

    current: Callable[[], Store | None]  # None: a new person with nothing saved yet
    save_profile: SaveProfile
    save_goal: SaveGoal
    name: str | None = None  # said when several share the computer
    how: str = ""  # said with the chat questions


def _saved_for(store: Store | None) -> tuple[Profile, list[Goal]]:
    return (store.get_profile(), store.list_goals()) if store else (Profile(), [])


class FirstSetup:
    """One per server, which over stdio is one session."""

    def __init__(
        self,
        store: Store,  # shared data only; whose records comes with each call
        *,
        province: Callable[[str], str],
        check_text: Callable[[str], str],
        ready: Callable[[Context], Awaitable[None]],
        form_wait: float = FORM_WAIT_SECONDS,
    ) -> None:
        self._store = store
        self._province = province
        self._check_text = check_text
        self._ready = ready  # waits for the first announcements
        self._form_wait = form_wait
        self._closed: bool = False

    async def __call__(
        self, ctx: Context, who: SetupTarget
    ) -> CallToolResult | InputRequiredResult:
        # A form that was declined or left open is not shown again; the list still is.
        if self._closed or not _shows_forms(ctx):
            return await self._list(who)
        round_trip = (ctx.protocol_version or "") >= _ROUND_TRIP
        answer = (ctx.input_responses or {}).get(_KEY) if round_trip else None
        if answer is None:
            profile, _ = await asyncio.to_thread(lambda: _saved_for(who.current()))
            schema = _schema(profile)
            message = f"Kişi: {who.name}. {_MESSAGE}" if who.name else _MESSAGE
            if round_trip:
                params = ElicitRequestFormParams(message=message, requested_schema=schema)
                return InputRequiredResult(input_requests={_KEY: ElicitRequest(params=params)})
            answer = await self._ask(ctx, message, schema)
        if not isinstance(answer, ElicitResult) or answer.action == "cancel":
            self._closed = True
            return await self._list(who, "Form yanıtlanmadı.")
        if answer.action == "decline":
            self._closed = True
            return _declined()
        content = dict(answer.content or {})
        if content.get("job"):  # whether the job exists is read from the announcements
            await self._ready(ctx)
        return await asyncio.to_thread(self._save, who, content)

    async def _list(self, who: SetupTarget, lead: str = "") -> CallToolResult:
        def saved() -> list[str]:
            store = who.current()
            return _saved_answers(*_saved_for(store)) if store else []

        lead = " ".join(x for x in (lead, who.how) if x)
        return _chat(lead, await asyncio.to_thread(saved))

    async def _ask(self, ctx: Context, message: str, schema: dict[str, Any]) -> ElicitResult | None:
        """The revisions up to 2025-11-25: the server sends its own request and waits."""
        try:
            with anyio.fail_after(self._form_wait):
                asked: ElicitResult = await ctx.session.elicit_form(
                    message=message,
                    requested_schema=schema,
                    related_request_id=ctx.request_context.request_id,
                )
                return asked
        except (TimeoutError, MCPError) as error:
            log.warning("kurulum formu yanıtlanmadı (%s)", type(error).__name__)
            return None

    def _save(self, who: SetupTarget, content: dict[str, Any]) -> CallToolResult:
        profile, _ = _saved_for(who.current())
        answers = _Answers(content, profile, who.save_profile, self._check_text)
        department = answers.education()
        answers.kpss()
        answers.birth_date()
        answers.person()
        answers.general_conditions()
        provinces = self._provinces(answers)
        jobs = [
            job
            for part in re.split(r"[,;\n]", answers.text("job"))
            if part.strip() and (job := answers.checked("Aradığınız iş", part.strip()))
        ]
        goal = self._goal(who, answers, jobs, department, provinces)
        self._suggest(answers, department)
        return self._answer(answers, goal, answers.words())

    def _provinces(self, answers: _Answers) -> list[str]:
        found = []
        for part in re.split(r"[,;/\n]| ve ", answers.text("provinces")):
            if not part.strip():
                continue
            try:
                found.append(self._province(part.strip()))
            except ToolError as error:
                answers.rejected.append(f"İl: {error}")
        return list(dict.fromkeys(found))

    def _goal(
        self,
        who: SetupTarget,
        answers: _Answers,
        jobs: list[str],
        department: str,
        provinces: list[str],
    ) -> str:
        """A goal only for someone who has none yet."""
        if _saved_for(who.current())[1]:
            if jobs or provinces:
                answers.notes.append(
                    "Kayıtlı bir iş hedefiniz olduğu için yeni hedef açmadım; formdaki il veya işi "
                    "ona eklememi isterseniz söyleyin."
                )
            return ""
        filters: list[dict[str, Any]] = []
        if jobs:
            filters.append({"field": "occupation", "values": jobs})
        elif department:
            filters.append({"field": "department", "values": [department]})
        if provinces:
            filters.append({"field": "province", "values": provinces})
        if not filters:
            return ""
        name = short(jobs[0] if jobs else department or "İlan araması", 80)
        try:
            return who.save_goal(name, filters)
        except ToolError as error:
            answers.rejected.append(f"İş hedefi: {error}")
            return ""

    def _suggest(self, answers: _Answers, department: str) -> None:
        book = self._store.code_book()
        if not department or book is None:
            return
        names = {fold(n): n for n in _programme_names(book, answers.text("education_level"))}
        wanted = fold(department)
        if wanted in names:
            return
        if close := get_close_matches(wanted, list(names), n=3, cutoff=0.8):
            answers.notes.append(
                f"Bölümü “{short(department, 60)}” olarak kaydettim. Resmî adı şunlardan biri mi: "
                f"{', '.join(names[c] for c in close)}?"
            )

    def _answer(self, answers: _Answers, goal: str, words: str) -> CallToolResult:
        lines: list[str] = []
        if answers.saved:
            lines += ["Formdan kaydedildi:", *[f"- {x}" for x in answers.saved]]
        if goal:
            lines += ["İş hedefi açıldı:", goal, "Değiştirmek için söylemeniz yeterli."]
        if not lines:
            lines.append(
                "Formdan hiçbir şey kaydedilmedi."
                if answers.rejected or words
                else "Formda bir bilgi yok; hiçbir şey kaydedilmedi. Profilsiz de arama yapılır."
            )
        lines += answers.notes
        lines += _listed("Kaydedilmedi:", answers.rejected)
        if words:
            lines += [
                "Kullanıcının “Eklemek istedikleriniz” alanına yazdığı (sunucu yorumlamadı, "
                "henüz kaydedilmedi):",
                f"<<<\n{words}\n>>>",
                "Bunu profil alanlarına, nitelik kodlarına veya hedef filtrelerine çevirin "
                "(kamu_update_profile, kamu_save_goal); hiçbirine uymayanı facts'e yazın. "
                "Anladığınızı gösterip onay alınca kaydedin. Formdaki bir alanla çelişiyorsa "
                "sorun; sessizce üzerine yazmayın.",
            ]
        out = SetupOut(form="saved", notes_text=words)
        return _reply("\n".join(lines), out)


def _listed(head: str, lines: Sequence[str]) -> list[str]:
    return [head, *[f"- {x}" for x in lines]] if lines else []
