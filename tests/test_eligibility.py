from datetime import date, datetime

import pytest

from kamu_ilan_mcp.conditions import check, code_of, extract
from kamu_ilan_mcp.eligibility import (
    GUIDE_NOTES,
    clauses_to_review,
    expand_groups,
    final_status,
    load_review,
    profile_hash,
    save_review,
    text_version_of,
    unlisted_department,
    with_codes,
)
from kamu_ilan_mcp.explain import codes_fit, fit_line
from kamu_ilan_mcp.models import (
    ISTANBUL,
    Check,
    Clause,
    ClauseReview,
    CodeBook,
    Condition,
    ConditionKind,
    ConditionValue,
    Education,
    EducationLevel,
    Job,
    Kpss,
    Language,
    Position,
    PositionDetails,
    Profile,
    QualificationCode,
    Review,
    ReviewGroup,
    SourceName,
    Status,
    Verdict,
)
from kamu_ilan_mcp.render import describe_profile
from kamu_ilan_mcp.store import Store
from kamu_ilan_mcp.text import split_clauses

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=ISTANBUL)
PARENT = "1- Vardiyalı çalışabilmek."
TEXT = "1- En az lise mezunu olmak.\n2- Seyahate engeli bulunmamak."
PROFILE = Profile(educations=[Education(level=EducationLevel.lisans)])


def make(text=TEXT, *, parent=PARENT, source=SourceName.kariyer_kapisi, status="ok", count=1):
    positions = [
        Position(
            id=f"{source.value}:1#{n}",
            title="Büro Personeli",
            text=text,
            clauses=split_clauses(text, prefix=f"p{n}c"),
        )
        for n in range(1, count + 1)
    ]
    return Job(
        id=f"{source.value}:1",
        source=source,
        source_key="1",
        institution="Kurum",
        title="Alım",
        official_url="https://example.test",
        closes_at=datetime(2027, 1, 7, 23, 59, tzinfo=ISTANBUL),
        text=parent,
        clauses=split_clauses(parent),
        positions=positions,
        text_status=status,
    )


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path / "db.sqlite3")
    yield value
    value.close()


def answers(*pairs):
    return [
        ClauseReview(clause_id=ident, verdict=Verdict(v), reason="gerekçe") for ident, v in pairs
    ]


def save(store, job, given, profile=PROFILE, position=0, version=None):
    target = job.positions[position]
    return save_review(
        store,
        job,
        target,
        profile,
        version or text_version_of(job, target),
        given,
        now=NOW,
    )


def status_of(store, job, profile=PROFILE, position=0):
    target = job.positions[position]
    checks = check(extract(job, target), profile, NOW)
    review = load_review(store, job, target, profile)
    return final_status(job, target, profile, checks, review)


GOOD = answers(("c1", "met"), ("p1c2", "met"))


def test_fully_checked_clauses_are_not_sent_again():
    job = make()
    checks = check(extract(job, job.positions[0]), PROFILE, NOW)
    found = clauses_to_review(job, job.positions[0], checks)
    assert [c.id for c in found.review] == ["c1", "p1c2"]


@pytest.mark.parametrize(
    "text",
    [
        "En az lise mezunu olmak ve güvenlik kartına sahip olmak.",
        "Tercih Sebebi Nitelikler\n\n• En az lise mezunu olmak.",
    ],
)
def test_partly_checked_clauses_stay_in_review(text):
    job = make(text, parent="")
    checks = check(extract(job, job.positions[0]), PROFILE, NOW)
    found = clauses_to_review(job, job.positions[0], checks)
    assert job.positions[0].clauses[-1].id in [c.id for c in found.review]


def test_unknown_server_check_keeps_the_clause_in_review():
    job = make("En az lise mezunu olmak.", parent="")
    checks = check(extract(job, job.positions[0]), Profile(), NOW)
    assert [c.id for c in clauses_to_review(job, job.positions[0], checks).review] == ["p1c1"]


def test_procedural_sections_are_separate_but_hidden_conditions_stay():
    text = (
        "GENEL ŞARTLAR\n1- Seyahate engeli bulunmamak.\n"
        "BAŞVURU ŞEKLİ VE TARİHİ\n"
        "1- Başvurular e-Devlet üzerinden yapılır.\n"
        "2- Adayların güvenlik kartına sahip olmak zorundadır.\n"
        "3- Posta ile yapılan başvurular dikkate alınmaz.\n"
        "4- Mezuniyet belgesi teslim edilir."
    )
    job = make(text, parent="")
    found = clauses_to_review(job, job.positions[0], [])
    review = {c.text for c in found.review}
    procedural = {c.text for c in found.procedural}
    assert "1- Başvurular e-Devlet üzerinden yapılır." in procedural
    assert "3- Posta ile yapılan başvurular dikkate alınmaz." in procedural
    assert "2- Adayların güvenlik kartına sahip olmak zorundadır." in review
    assert "4- Mezuniyet belgesi teslim edilir." in review
    assert "1- Seyahate engeli bulunmamak." in review
    assert len(review) + len(procedural) + len(found.settled) == len(job.positions[0].clauses)


def test_grouped_answers_expand():
    found = expand_groups(
        [ReviewGroup(verdict=Verdict.met, clause_ids=["c1", "c2"], reason="uygun")]
    )
    assert [(a.clause_id, a.verdict, a.reason) for a in found] == [
        ("c1", Verdict.met, "uygun"),
        ("c2", Verdict.met, "uygun"),
    ]


@pytest.mark.parametrize(
    ("given", "named"),
    [
        (answers(("c1", "met")), "p1c2"),
        (answers(("c1", "met"), ("c1", "met"), ("p1c2", "met")), "c1"),
        (answers(("c1", "met"), ("p1c2", "met"), ("z9", "met")), "z9"),
    ],
)
def test_bad_clause_ids_are_rejected_by_name(store, given, named):
    with pytest.raises(ValueError, match=named):
        save(store, make(), given)


def test_stale_text_version_is_rejected(store):
    with pytest.raises(ValueError, match="metni değişmiş"):
        save(store, make(), GOOD, version="000000000000")


def test_complete_positive_review_is_eligible(store):
    result = save(store, make(), GOOD)
    assert result.eligibility.status == Status.eligible
    assert result.eligibility.decided_by == "ai"
    assert status_of(store, make()).status == Status.eligible


def test_without_review_the_best_is_maybe(store):
    found = status_of(store, make())
    assert (found.status, found.decided_by) == (Status.maybe, "server")


def test_one_unknown_answer_gives_maybe(store):
    result = save(store, make(), answers(("c1", "met"), ("p1c2", "unknown")))
    assert result.eligibility.status == Status.maybe


def test_one_not_met_answer_shows_its_sentence(store):
    result = save(store, make(), answers(("c1", "met"), ("p1c2", "not_met")))
    assert result.eligibility.status == Status.not_eligible
    assert "Seyahate engeli bulunmamak" in result.eligibility.reasons[0]


def test_ai_cannot_override_a_server_rejection(store):
    profile = Profile(educations=[Education(level=EducationLevel.ilkokul)])
    result = save(store, make(), GOOD, profile=profile)
    assert result.eligibility.status == Status.not_eligible
    assert result.eligibility.decided_by == "server"


def test_missing_profile_data_stays_maybe_and_is_named(store):
    given = answers(("c1", "met"), ("p1c1", "met"), ("p1c2", "met"))
    result = save(store, make(), given, profile=Profile())
    assert result.eligibility.status == Status.maybe
    assert result.eligibility.missing_profile_fields == ["educations"]


def test_department_wording_can_be_settled_by_the_review(store):
    text = "Üniversitelerin lisans düzeyinde Mimarlık bölümünden mezun olmak."
    profile = Profile(educations=[Education(level=EducationLevel.lisans, department="Mimar")])
    job = make(text, parent="")
    result = save(store, job, answers(("p1c1", "met")), profile=profile)
    assert result.eligibility.status == Status.eligible


@pytest.mark.parametrize(
    "job", [make(source=SourceName.kamu_ik), make(status="unreadable"), make(status="missing")]
)
def test_unofficial_or_unread_text_is_never_eligible(store, job):
    result = save(store, job, GOOD)
    assert result.eligibility.status == Status.maybe


def test_profile_change_invalidates_the_review(store):
    save(store, make(), GOOD)
    changed = PROFILE.model_copy(update={"birth_date": date(1990, 1, 1)})
    assert load_review(store, make(), make().positions[0], changed) is None
    assert status_of(store, make(), profile=changed).status == Status.maybe


def test_text_change_invalidates_the_review(store):
    save(store, make(), GOOD)
    changed = make(TEXT.replace("Seyahate", "Geceleri seyahate"))
    assert status_of(store, changed).status == Status.maybe


def test_parent_answers_are_reused_for_sibling_positions(store):
    job = make(count=2, parent=PARENT)
    save(store, job, answers(("c1", "met"), ("p1c2", "met"), ("p1c1", "met")))
    checks = check(extract(job, job.positions[1]), PROFILE, NOW)
    needed = [c.id for c in clauses_to_review(job, job.positions[1], checks).review]
    given = answers(*[(ident, "met") for ident in needed if ident != "c1"])
    result = save(store, job, given, position=1)
    assert result.eligibility.status == Status.eligible


def test_position_specific_parent_wording_is_not_reused(store):
    parent = "1- Tercih edilen pozisyonun özel niteliklerini taşımak."
    job = make(count=2, parent=parent)
    checks = check(extract(job, job.positions[0]), PROFILE, NOW)
    needed = [c.id for c in clauses_to_review(job, job.positions[0], checks).review]
    save(store, job, answers(*[(ident, "met") for ident in needed]))
    with pytest.raises(ValueError, match="c1"):
        save(store, job, answers(("p2c1", "met"), ("p2c2", "met")), position=1)


@pytest.mark.parametrize(
    "clause",
    [
        "Herhangi bir fakültenin şu alanlarından mezun sayılmak.",
        "2026 KPSS sonucunda tabloda gösterilen asgari puanı almış olmak.",
        "35 yaşından gün almamış bulunmak.",
        "Cinsiyeti tabloda gösterildiği gibi olmak.",
        "Askerlik hizmetini tabloda gösterildiği şekilde yapmış olmak.",
    ],
)
def test_an_answered_sentence_settles_what_the_server_could_not_read(store, clause):
    profile = Profile(
        educations=[Education(level=EducationLevel.lisans)],
        birth_date=date(1995, 1, 1),
        gender="male",
        military_status="completed",
        kpss=[Kpss(type="P3", score=80, year=2026)],
    )
    job = make(f"1- {clause}")
    ids = [c.id for c in job.clauses + job.positions[0].clauses]
    result = save(store, job, answers(*[(i, "met") for i in ids]), profile=profile)
    assert result.eligibility.status == Status.eligible
    unsure = save(store, job, answers(*[(i, "unknown") for i in ids]), profile=profile)
    assert unsure.eligibility.status == Status.maybe
    refused = save(store, job, answers(*[(i, "not_met") for i in ids]), profile=profile)
    assert refused.eligibility.status == Status.not_eligible


@pytest.mark.parametrize(
    "clause",
    [
        "Herhangi bir fakültenin şu alanlarından mezun sayılmak.",
        "2026 KPSS sonucunda tabloda gösterilen asgari puanı almış olmak.",
        "35 yaşından gün almamış bulunmak.",
        "Cinsiyeti tabloda gösterildiği gibi olmak.",
        "Askerlik hizmetini tabloda gösterildiği şekilde yapmış olmak.",
    ],
)
def test_calling_a_sentence_no_condition_never_closes_a_server_check(store, clause):
    profile = Profile(
        educations=[Education(level=EducationLevel.lisans)],
        birth_date=date(1995, 1, 1),
        gender="male",
        military_status="completed",
        kpss=[Kpss(type="P3", score=80, year=2026)],
    )
    job = make(f"1- {clause}")
    ids = [c.id for c in job.clauses + job.positions[0].clauses]
    given = answers(*[(i, "not_a_condition") for i in ids])
    result = save(store, job, given, profile=profile)
    assert result.eligibility.status == Status.maybe
    assert any(
        clause in reason and "resmî ilandan kontrol edin" in reason
        for reason in result.eligibility.reasons
    )


@pytest.mark.parametrize("own", ["not_a_condition", "unknown"])
def test_a_met_copy_never_overrides_the_sentence_own_answer(own):
    sentence = "1- Cinsiyeti tabloda gösterildiği gibi olmak."
    job = make(sentence, parent=sentence)
    target = job.positions[0]
    profile = PROFILE.model_copy(update={"gender": "male"})
    review = Review(
        position_id=target.id,
        profile_hash=profile_hash(profile),
        text_version=text_version_of(job, target),
        answers=answers(("c1", "met"), ("p1c1", own)),
    )
    checks = check(extract(job, target), profile, NOW)
    found = final_status(job, target, profile, checks, review)
    assert found.status == Status.maybe
    assert any(c.condition.clause_id == "p1c1" for c in checks)


def test_an_answer_never_stands_in_for_a_missing_profile_field(store):
    job = make("1- 35 yaşından gün almamış bulunmak.")
    ids = [c.id for c in job.clauses + job.positions[0].clauses]
    result = save(store, job, answers(*[(i, "met") for i in ids]), profile=Profile(gender="male"))
    assert result.eligibility.status == Status.maybe


def test_a_server_rejection_is_not_undone_by_an_answer(store):
    job = make("En az doktora mezunu olmak.")
    ids = [c.id for c in job.clauses + job.positions[0].clauses]
    result = save(store, job, answers(*[(i, "met") for i in ids]))
    assert result.eligibility.status == Status.not_eligible


@pytest.mark.parametrize("source", [SourceName.kamu_ik, SourceName.kariyer_kapisi])
def test_without_a_readable_announcement_a_full_review_stays_maybe(store, source):
    status = "ok" if source == SourceName.kamu_ik else "missing"
    job = make("1- 35 yaşından gün almamış bulunmak.", source=source, status=status)
    ids = [c.id for c in job.clauses + job.positions[0].clauses]
    result = save(store, job, answers(*[(i, "met") for i in ids]))
    assert result.eligibility.status == Status.maybe


def test_the_first_reasons_name_every_kind_of_open_requirement():
    lines = [f"{n}- Herhangi bir fakültenin {n}. alanlarından mezun sayılmak." for n in range(1, 9)]
    job = make("\n".join(lines) + "\n9- 35 yaşından gün almamış bulunmak.", parent="")
    target = job.positions[0]
    found = final_status(job, target, PROFILE, check(extract(job, target), PROFILE, NOW), None)
    assert any("yaş şartı" in reason for reason in found.reasons[:2])


def test_an_answered_identical_copy_settles_a_sentence(store):
    sentence = "1- Cinsiyeti tabloda gösterildiği gibi olmak."
    job = make(sentence, parent=sentence)
    target = job.positions[0]
    profile = PROFILE.model_copy(update={"gender": "male"})
    checks = check(extract(job, target), profile, NOW)
    review = Review(
        position_id=target.id,
        profile_hash=profile_hash(profile),
        text_version=text_version_of(job, target),
        answers=answers(("c1", "met")),
    )
    found = final_status(job, target, profile, checks, review)
    assert not any("çözemedi" in reason for reason in found.reasons)


# --- Hidden sentences --------------------------------------------------------


def hidden(job, position=0):
    target = job.positions[position]
    return clauses_to_review(job, target, check(extract(job, target), PROFILE, NOW))


@pytest.mark.parametrize(("level", "verdict"), [("lise", "met"), ("doktora", "not_met")])
def test_sentences_the_server_decided_are_listed_with_their_verdict(level, verdict):
    found = hidden(make(f"En az {level} mezunu olmak.", parent=""))
    assert [(x.clause.id, x.verdict) for x in found.settled] == [("p1c1", Verdict(verdict))]
    assert not found.procedural and not found.review


def test_a_sentence_repeated_by_the_position_follows_its_copy():
    sentence = "En az lise mezunu olmak."
    found = hidden(make(sentence, parent=sentence))
    assert [x.clause.id for x in found.settled] == ["c1", "p1c1"]
    asked = hidden(make("Seyahate engeli bulunmamak.", parent="Seyahate engeli bulunmamak."))
    assert [c.id for c in asked.elsewhere] == ["c1"] and not asked.procedural


@pytest.mark.parametrize(
    "sentence",
    [
        "Başvurusunu yaptıktan sonra belgeyi en geç 05/01/2027 tarihine kadar elden teslim "
        "etmeyen adayların başvuruları geçersiz sayılacaktır.",
        "Başvurunun kabul edilebilmesi için başvuru belgesini Genel Evrak Birimine şahsen "
        "teslim etmeleri gerekmektedir.",
    ],
)
def test_an_action_the_application_depends_on_is_shown(store, sentence):
    job = make(parent=f"BAŞVURU ŞEKLİ VE TARİHİ\n{sentence}")
    found = hidden(job)
    assert [c.id for c in found.required_actions] == ["c2"]
    assert "c2" not in [c.id for c in found.procedural]
    plain = hidden(make(parent="BAŞVURU ŞEKLİ VE TARİHİ\nBaşvurular internetten alınır."))
    assert not plain.required_actions and found.review == plain.review


# --- Position copies of a shared sentence -------------------------------------


def copies():
    general = "Gece çalışabilmek."
    return make(general, parent=general, count=2)


def test_a_met_copy_of_a_general_sentence_is_not_asked_again(store):
    job = copies()
    save(store, job, answers(("p1c1", "met")))
    review = load_review(store, job, job.positions[1], PROFILE)
    assert review is not None and "p2c1" in {a.clause_id for a in review.answers}
    save(store, job, [], position=1)


@pytest.mark.parametrize("verdict", ["not_met", "unknown", "not_a_condition"])
def test_only_a_met_copy_is_reused(store, verdict):
    job = copies()
    save(store, job, answers(("p1c1", "met")))
    save(store, job, answers(("p1c1", verdict)))
    assert load_review(store, job, job.positions[1], PROFILE) is None


# --- Review load -------------------------------------------------------------


def review_ids(job, position=0):
    target = job.positions[position]
    needed = clauses_to_review(job, target, check(extract(job, target), PROFILE, NOW))
    return [c.id for c in needed.review]


def test_a_sentence_the_position_repeats_is_reviewed_once():
    job = make("Seyahate engeli bulunmamak.", parent="Seyahate engeli bulunmamak.")
    assert review_ids(job) == ["p1c1"]


BLOCKS = """1) Avukat pozisyonu için:
a) Hukuk fakültesinden mezun olmak.
b) Avukatlık ruhsatnamesine sahip olmak.
2) Aşçı pozisyonu için:
a) Aşçılık bölümünden mezun olmak.
b) En az iki yıl aşçılık yapmış olmak.
3) Tüm adaylar gece çalışabilecek durumda olmak zorundadır."""
OWN = "a) Aşçılık bölümünden mezun olmak.\nb) En az iki yıl aşçılık yapmış olmak."


def test_the_blocks_of_other_positions_are_not_reviewed():
    assert review_ids(make(OWN, parent=BLOCKS)) == ["c4", "c7", "p1c1", "p1c2"]


def test_blocks_stay_when_the_own_block_is_not_identified():
    job = make("Aşçı olarak çalışacaktır.", parent=BLOCKS)
    assert review_ids(job) == ["c1", "c2", "c3", "c4", "c5", "c6", "c7", "p1c1"]


@pytest.mark.parametrize(
    "sentence",
    [
        "Başarı listesi yazılı sınav sonuçlarına göre hazırlanacaktır.",
        "Adaylar yerleştirme sonuçlarını kurumun internet sitesinden görüntüleyebilecektir.",
        "Sınav sonuçlarına ilişkin itirazlar beş iş günü içinde komisyonca incelenir.",
        "Her pozisyon için ilan edilen kontenjan sayısı kadar asil ve yedek aday belirlenecektir.",
        "Başvurular 28/12/2026 - 11/01/2027 tarihleri arasında dijital ortamda alınacaktır.",
        "Sınava katılmayan adaylar sınav hakkını kaybetmiş sayılacaktır.",
        "Sözlü sınav puanı komisyon üyelerince verilen puanların aritmetik ortalaması alınarak "
        "belirlenecektir.",
        "Posta ile yapılan başvurular kabul edilmeyecektir.",
    ],
)
def test_a_sentence_that_requires_nothing_is_not_reviewed(sentence):
    job = make(parent=f"1- {sentence}")
    assert "c1" not in review_ids(job)


@pytest.mark.parametrize(
    "sentence",
    [
        "Başvurular şahsen yapılacak olup adayların Ankara'da ikamet etmesi gerekir.",
        "Sınav sonuçlarına göre 35 yaşından gün almamış adaylar yedek belirlenecektir.",
        "Sınava katılacak adayların lisans mezunu olmaları zorunludur.",
        "Başvurular internetten alınacaktır; yalnız erkek adaylar başvurabilir.",
        "Atanacaklar vardiyalı çalışacaktır.",
        "Yazılı sınava en az 70 KPSS puanı olanlar çağrılacaktır.",
        "Sonuçlar ilan edilecektir. Güvenlik kartı ibraz edemeyenlerin başvurusu alınmaz.",
    ],
)
def test_a_doubtful_sentence_stays_in_the_review(sentence):
    job = make(parent=f"1- {sentence}")
    assert "c1" in review_ids(job)


GROUPS = """1- Java Uzmanı pozisyonunda istihdam edilebilmek için;
a) Java bilmek.
b) Aşağıdaki alanlardan birinde çalışmış olmak:
1. Bankacılık alanı.
2- Ağ Uzmanı pozisyonunda istihdam edilebilmek için;
a) Ağ yönetimi bilmek.
3) Tüm adaylar gece çalışabilecek durumda olmak zorundadır."""


def test_blocks_headed_by_the_post_to_be_filled_are_recognised():
    job = make("a) Ağ yönetimi bilmek.", parent=GROUPS)
    assert review_ids(job) == ["c5", "c7", "p1c1"]


def test_an_own_block_that_is_worded_a_little_differently_stays():
    parent = (
        "1) Teknisyen pozisyonu için:\na) Elektrik bölümünden mezun olmak.\n"
        "2) Aşçı pozisyonu için:\na) Aşçılık bölümünden mezun olmak.\n"
        "b) Aşçılık belgesine sahip olmak.\nc) Gece çalışabilmek."
    )
    own = (
        "a) Aşçılık bölümünden mezun olmak.\nb) Aşçılık belgesine sahip olmak.\n"
        "c) Vardiyalı çalışabilmek."
    )
    other = "3) Şoför pozisyonu için:\na) Ağır vasıta ehliyetine sahip olmak."
    job = make(own, parent=f"{parent}\n{other}")
    # Identified by no block repeated whole: nothing but the repeats is left out.
    assert review_ids(job) == ["c1", "c2", "c3", "c6", "c7", "c8", "p1c1", "p1c2", "p1c3"]


def test_the_block_under_the_own_heading_is_never_dropped():
    parent = (
        "1- Java Uzmanı pozisyonunda istihdam edilebilmek için;\na) Java bilmek.\n"
        "b) Spring bilmek.\n"
        "2- DevOps Uzmanı pozisyonunda istihdam edilebilmek için;\na) Linux bilmek."
    )
    own = (
        "1- Java Uzmanı pozisyonunda istihdam edilebilmek için;\na) İleri Java bilmek.\n"
        "b) İleri Spring bilmek.\n"
        "2- DevOps Uzmanı pozisyonunda istihdam edilebilmek için;\na) Linux bilmek."
    )
    assert review_ids(make(own, parent=parent))[:2] == ["c2", "c3"]


def test_a_sentence_that_opens_a_list_stays_in_the_review():
    text = "1- Başarı listesi, yapılacak yazılı ve sözlü aşamalardan sonra hazırlanacaktır; aday;"
    job = make(parent=text)
    assert "c1" in review_ids(job)


# --- What one position's review says about the others ------------------------


def two_posts(parent):
    job = make("Başvuru formu doldurulacaktır.", parent=parent, count=2)
    job.positions[0].title, job.positions[1].title = "Aşçı", "Şoför"
    return job


@pytest.mark.parametrize("verdict", ["not_met", "not_a_condition", "unknown"])
def test_only_a_met_answer_is_shared_with_siblings(store, verdict):
    job = two_posts("Gece çalışabilmek.")
    cook = job.positions[0]
    ids = [c.id for c in job.clauses + cook.clauses]
    save(store, job, answers(*[(i, verdict) for i in ids]))
    assert status_of(store, job, position=1).status == Status.maybe


@pytest.mark.parametrize(
    "sentence",
    [
        "Aşçı adayları için hijyen belgesi gereklidir.",
        "Şoför adayları için SRC belgesine sahip olmak.",
        "Şoförler SRC belgesi almış olmalıdır.",
        "Erkek adaylar gece çalışabilmelidir.",
    ],
)
def test_a_sentence_about_one_role_or_group_is_never_shared(store, sentence):
    job = two_posts(sentence)
    ids = [c.id for c in job.clauses + job.positions[0].clauses]
    save(store, job, answers(*[(i, "met") for i in ids]))
    review = load_review(store, job, job.positions[1], PROFILE)
    assert review is None or "c1" not in {a.clause_id for a in review.answers}


def test_a_met_answer_about_everyone_is_shared(store):
    job = two_posts("Gece çalışabilmek.")
    ids = [c.id for c in job.clauses + job.positions[0].clauses]
    save(store, job, answers(*[(i, "met") for i in ids]))
    review = load_review(store, job, job.positions[1], PROFILE)
    assert review is not None and [a.clause_id for a in review.answers] == ["c1"]


# --- Refusals ----------------------------------------------------------------


@pytest.mark.parametrize(
    "sentence",
    [
        "Kurumumuzdan daha önce ayrılanlar müracaat edemez.",
        "Disiplin cezası alanların başvurusu kabul edilmez.",
        "İki kez atanıp vazgeçenler alınmaz.",
        "Sonuçlar ilan edilecek, ikinci kez başvuranlar değerlendirilmeyecektir.",
        "Emekliler sınava katılamaz.",
        "Borcu bulunanların başvurusu reddedilecektir.",
        "Eşi kurumda çalışanlar atanmayacak, başvuruları geçerli sayılmaz.",
        "Bu durumdakiler işe alınmayacaktır.",
    ],
)
def test_a_refusal_under_a_procedure_heading_is_reviewed(sentence):
    job = make(parent=f"BAŞVURU ŞEKLİ VE TARİHİ\n{sentence}")
    assert "c2" in review_ids(job)


def test_nothing_checked_and_nothing_answered_is_never_eligible(store):
    job = make("", parent="BAŞVURU ŞEKLİ VE TARİHİ\nBaşvurular internetten alınır.")
    result = save(store, job, [])
    assert result.eligibility.status == Status.maybe


def test_a_heading_about_evaluation_is_not_read_as_a_refusal():
    job = make(parent="BAŞVURULARIN DEĞERLENDİRİLMESİ VE SONUÇLARIN DUYURULMASI\nMetin.")
    assert "c1" not in review_ids(job)


def test_an_unconfirmed_sentence_is_named_with_a_short_quote(store):
    sentence = "Adayların öğrenim durumu uygun görülen belgelerle ayrıca değerlendirilecek olanlar."
    job = make(parent=sentence)
    profile = PROFILE.model_copy(update={"gender": "male"})
    target = job.positions[0]
    checks = [
        Check(
            condition=Condition(
                kind=ConditionKind.gender,
                value=ConditionValue(options=["unclear"]),
                clause_id="c1",
            ),
            verdict=Verdict.unknown,
            reason="İlanda cinsiyet şartı olabilecek bir ifade var; sunucu bunu çözemedi.",
        )
    ]
    review = Review(
        position_id=target.id,
        profile_hash=profile_hash(profile),
        text_version=text_version_of(job, target),
        answers=answers(("c1", "not_a_condition")),
    )
    found = final_status(job, target, profile, checks, review)
    assert found.status == Status.maybe
    reason = next(r for r in found.reasons if "doğrulanmadı" in r)
    assert reason.startswith("c1 cümlesi (“Adayların öğrenim durumu")
    assert "…”)" in reason.split(" İlandaki cümle:")[0]


# --- ÖSYM qualification codes (texts and rows from the KPSS-2026/2 guide) -----

ROUND = "KPSS-2026/2"
MEANINGS = {
    "1101": ("Cinsiyeti erkek olmak.", "ozel", []),
    "1103": ("Cinsiyeti kadın olmak.", "ozel", []),
    "2001": ("Ortaöğretim Kurumlarının herhangi bir alanından mezun olmak.", "ortaogretim", []),
    "4001": ("Herhangi bir lisans programından mezun olmak.", "lisans", []),
    "4685": (
        "İnşaat Mühendisliği lisans programından mezun olmak.",
        "lisans",
        ["İnşaat Mühendisliği"],
    ),
    "4689": (
        "Jeodezi ve Fotogrametri Mühendisliği veya Harita Mühendisliği lisans programından "
        "mezun olmak.",
        "lisans",
        ["Jeodezi ve Fotogrametri Mühendisliği", "Harita Mühendisliği"],
    ),
    "6506": ("B Sınıfı Sürücü Belgesi sahibi olmak.", "ozel", []),
    "6510": ("C Sınıfı Sürücü Belgesi sahibi olmak.", "ozel", []),
    "7111": ("Son 5 yıl içinde en az YDS C düzeyinde İngilizce yeterliği almış olmak.", "ozel", []),
    "7257": ("Seyahate ve/veya arazide çalışmaya uygun olmak.", "ozel", []),
}
BOOK = CodeBook(
    round=ROUND,
    codes={
        code: QualificationCode(code=code, text=text, level=level, programs=programs)
        for code, (text, level, programs) in MEANINGS.items()
    },
)
ENGINEER = Profile(
    educations=[Education(level=EducationLevel.lisans, department="Harita Mühendisliği")],
    kpss=[Kpss(type="P3", score=80, year=2026)],
    gender="male",
    driving_licences=["B"],
    general_conditions_confirmed_on=date(2026, 12, 1),
)


def row(codes, level=EducationLevel.lisans, book=BOOK):
    position = Position(
        id="osym:1#302010136",
        title="Mühendis",
        codes=codes,
        osym_code="302010136",
        structured=PositionDetails(education=level),
    )
    job = Job(
        id="osym:1",
        source=SourceName.osym,
        source_key="1",
        institution="AFET VE ACİL DURUM YÖNETİMİ BAŞKANLIĞI",
        title="KPSS-2026/2",
        official_url="https://example.test",
        code_round=ROUND,
        positions=[position],
    )
    return job, with_codes(job, position, book)


def verdict_of(codes, profile, store=None, answered=None, level=EducationLevel.lisans):
    """The status of a row, with every open sentence answered when ``answered`` is given."""
    job, position = row(codes, level)
    checks = check(extract(job, position), profile, NOW)
    if answered is None:
        return final_status(job, position, profile, checks, None)
    needed = clauses_to_review(job, position, checks).review
    given = answers(*[(c.id, answered) for c in needed])
    saved = save_review(
        store, job, position, profile, text_version_of(job, position), given, now=NOW
    )
    return saved.eligibility


def test_each_code_is_a_sentence_with_its_official_text():
    _job, position = row(["4689", "7257"])
    texts = {c.id: c.text for c in position.clauses}
    assert "Harita Mühendisliği" in texts["k4689"] and "arazide" in texts["k7257"]


def test_an_unproven_code_never_yields_uygun():
    assert verdict_of(["4689", "7257"], ENGINEER).status == Status.maybe


GUIDE = "Bütün kodlar profilinize uyuyor; kılavuzda bu kuruma özel şart olup olmadığına bakın."


def only_the_guide_is_open(found, note=GUIDE):
    """Every code is met, yet the guide may hold conditions the row does not show."""
    assert found.status == Status.maybe
    assert found.reasons == [note]


def test_all_codes_proven_or_answered_is_still_not_uygun(store):
    found = verdict_of(["4689", "7257"], ENGINEER, store, answered="met")
    only_the_guide_is_open(found, BY_REVIEW)  # 7257 is closed by the answer


def test_an_empty_review_cannot_raise_a_row_the_server_already_proves(store):
    job, position = row(["4689"])
    checks = check(extract(job, position), ENGINEER, NOW)
    assert not clauses_to_review(job, position, checks).review
    # No sentence to review, so none is reported as unread.
    only_the_guide_is_open(final_status(job, position, ENGINEER, checks, None))
    version = text_version_of(job, position)
    saved = save_review(store, job, position, ENGINEER, version, [], now=NOW)
    only_the_guide_is_open(saved.eligibility)


def test_one_education_code_of_the_row_is_enough(store):
    only_the_guide_is_open(verdict_of(["4685", "4689"], ENGINEER, store, answered="met"))
    job, position = row(["4685", "4689"])
    asked = clauses_to_review(job, position, check(extract(job, position), ENGINEER, NOW))
    assert "k4685" not in [c.id for c in asked.review]


def test_an_unmet_alternative_never_rejects(store):
    other = ENGINEER.model_copy(
        update={"educations": [Education(level=EducationLevel.lisans, department="Maden")]}
    )
    job, position = row(["4685", "4689"])
    checks = check(extract(job, position), other, NOW)
    version = text_version_of(job, position)
    needed = [c.id for c in clauses_to_review(job, position, checks).review]
    given = answers(*[(i, "not_met" if i == "k4685" else "unknown") for i in needed])
    saved = save_review(store, job, position, other, version, given, now=NOW)
    assert saved.eligibility.status == Status.maybe
    refused = answers(*[(i, "not_met" if i in ("k4685", "k4689") else "met") for i in needed])
    saved = save_review(store, job, position, other, version, refused, now=NOW)
    assert saved.eligibility.status == Status.not_eligible


def test_every_special_code_is_required():
    found = verdict_of(["4689", "6506", "6510"], ENGINEER)
    assert found.status != Status.eligible
    woman = ENGINEER.model_copy(update={"gender": "female"})
    assert verdict_of(["1101", "4689"], woman).status == Status.not_eligible


def test_a_lower_diploma_cannot_meet_a_higher_one():
    lise = ENGINEER.model_copy(update={"educations": [Education(level=EducationLevel.lise)]})
    assert verdict_of(["4001"], lise).status == Status.not_eligible
    # A higher diploma does not prove a lower-level code either way.
    found = verdict_of(["2001"], ENGINEER, level=EducationLevel.lise)
    assert found.status == Status.maybe


@pytest.mark.parametrize(
    ("update", "status"),
    [
        ({"codes_not_met": ["7257"]}, Status.not_eligible),
        ({"codes": ["7257"]}, Status.maybe),
    ],
)
def test_the_codes_the_user_states_close_their_conditions(store, update, status):
    profile = ENGINEER.model_copy(update=update)
    job, position = row(["4689", "7257"])
    checks = check(extract(job, position), profile, NOW)
    needed = [c.id for c in clauses_to_review(job, position, checks).review]
    assert "k7257" not in needed
    given = answers(*[(i, "met") for i in needed])
    version = text_version_of(job, position)
    saved = save_review(store, job, position, profile, version, given, now=NOW)
    assert saved.eligibility.status == status
    if status == Status.maybe:
        only_the_guide_is_open(saved.eligibility)


def test_a_code_missing_from_the_book_stays_open():
    job, position = row(["4689", "9999"])
    assert "9999" in {c.id: c.text for c in position.clauses}["k9999"]
    checks = check(extract(job, position), ENGINEER, NOW)
    assert final_status(job, position, ENGINEER, checks, None).status == Status.maybe


def test_a_row_without_a_book_is_never_decided():
    job, _position = row(["4001", "1103"], book=None)
    checks = check(extract(job, job.positions[0]), ENGINEER, NOW)
    found = final_status(job, job.positions[0], ENGINEER, checks, None)
    assert found.status == Status.maybe


def test_a_book_of_another_round_is_not_used():
    job, position = row(["1103"], book=BOOK.model_copy(update={"round": "KPSS-2025/2"}))
    checks = check(extract(job, position), ENGINEER, NOW)
    assert final_status(job, position, ENGINEER, checks, None).status == Status.maybe


def test_a_row_without_an_education_code_cannot_become_uygun(store):
    found = verdict_of(["7257"], ENGINEER, store, answered="met")
    assert found.status == Status.maybe


def test_without_the_kpss_score_of_the_level_a_row_is_not_uygun(store):
    profile = ENGINEER.model_copy(update={"kpss": [Kpss(type="P93", score=90, year=2026)]})
    found = verdict_of(["4689"], profile, store, answered="met")
    assert found.status == Status.maybe


def test_a_language_code_needs_a_look_at_the_date():
    profile = ENGINEER.model_copy(
        update={"languages": [Language(name="İngilizce", exam="YDS", score=75)]}
    )
    found = verdict_of(["4689", "7111"], profile)
    assert found.status == Status.maybe
    assert any("5 yıl" in reason for reason in found.reasons)


# --- what a trial with a real assistant showed ---------------------------------

MORE = {
    "3173": (
        "Muhasebe ve Vergi Uygulamaları veya Muhasebe önlisans programlarının birinden mezun olmak."
    ),
    "3249": "Bilgisayar Programcılığı önlisans programından mezun olmak.",
    "6551": "Özel Güvenlik Görevlisi Kimlik Kartı sahibi olmak.",
    "7300": "Bu kadro/pozisyonda vardiya sistemi uygulanmaktadır.",
    "7303": "Bakınız: Başvurma Özel Şartları - Koruma Ve Güvenlik Görevlisi",
}
MORE_BOOK = CodeBook(
    round=ROUND,
    codes={
        code: QualificationCode(
            code=code,
            text=text,
            level="ozel" if code[0] in "67" else "onlisans",
            detail="Özel güvenlik kimlik kartı sahibi olmak." if code == "7303" else "",
        )
        for code, text in MORE.items()
    },
)
PROGRAMMER = Profile(
    educations=[Education(level=EducationLevel.onlisans, department="Bilgisayar Programcılığı")],
    kpss=[Kpss(type="P93", score=80, year=2026)],
    general_conditions_confirmed_on=date(2026, 12, 1),
)


def judged(codes, profile=PROGRAMMER):
    job, position = row(codes, EducationLevel.onlisans, MORE_BOOK)
    checks = check(extract(job, position), profile, NOW)
    return job, position, checks


def reason_of(checks, code):
    return next(c.reason for c in checks if c.condition.clause_id == f"k{code}")


def test_a_department_missing_from_a_complete_list_is_said_and_flagged():
    job, position, checks = judged(["3173"])
    assert reason_of(checks, "3173") == (
        "Bölümünüz (Bilgisayar Programcılığı) bu kodun bölüm listesinde yok."
    )
    found = final_status(job, position, PROGRAMMER, checks, None)
    assert found.status == Status.maybe
    assert unlisted_department(checks)


@pytest.mark.parametrize(
    ("codes", "update"),
    [
        (["3249"], {}),  # listed
        (["3173", "3249"], {}),  # another code of the row lists it
        (["3173", "3999"], {}),  # a code nobody could read may list it
        (["3173"], {"codes": ["3173"]}),  # the user says it is met
        (["3173"], {"educations": [Education(level=EducationLevel.onlisans)]}),
    ],
)
def test_no_flag_while_the_department_may_still_count(codes, update):
    _job, _position, checks = judged(codes, PROGRAMMER.model_copy(update=update))
    assert not unlisted_department(checks)


def test_a_review_that_confirms_the_education_code_removes_the_flag(store):
    job, position, checks = judged(["3173"])
    given = answers(("k3173", "met"))
    version = text_version_of(job, position)
    saved = save_review(store, job, position, PROGRAMMER, version, given, now=NOW)
    assert not unlisted_department(checks, saved.review)


@pytest.mark.parametrize(
    ("certificate", "verdict"),
    [
        ("Özel güvenlik kimlik kartı (silahsız)", Verdict.met),
        ("Silahlı Özel Güvenlik Görevlisi Kimlik Kartı", Verdict.met),
        ("Özel güvenlik sertifikası", Verdict.unknown),
        ("Özel güvenlik kimlik kartı yok", Verdict.unknown),
        ("Özel güvenlik kimlik kartı (süresi dolmuş)", Verdict.unknown),
    ],
)
def test_a_certificate_that_names_the_security_card_meets_its_code(certificate, verdict):
    profile = PROGRAMMER.model_copy(update={"certificates": [certificate]})
    _job, _position, checks = judged(["6551", "7303"], profile)
    by_code = {c.condition.clause_id: c.verdict for c in checks}
    assert by_code["k6551"] == verdict and by_code["k7303"] == Verdict.unknown


def test_a_shift_work_code_is_information():
    job, position, checks = judged(["3249", "7300"])
    found = final_status(job, position, PROGRAMMER, checks, None)
    assert found.reasons == [GUIDE]
    asked = clauses_to_review(job, position, checks)
    assert [c.id for c in asked.procedural] == ["k7300"] and not asked.review
    unwilling = PROGRAMMER.model_copy(update={"codes_not_met": ["7300"]})
    job, position, checks = judged(["3249", "7300"], unwilling)
    assert final_status(job, position, unwilling, checks, None).status == Status.not_eligible


def test_an_empty_review_does_not_claim_to_have_read_anything(store):
    job, position, _checks = judged(["3249"])
    version = text_version_of(job, position)
    saved = save_review(store, job, position, PROGRAMMER, version, [], now=NOW)
    assert saved.eligibility.decided_by == "server"


def test_an_empty_review_of_an_announcement_adds_no_review_sentence(store):
    job = make("1- Kamu haklarından mahrum bulunmamak.", parent="")
    position = job.positions[0]
    profile = Profile(general_conditions_confirmed_on=date(2026, 12, 1))
    version = text_version_of(job, position)
    found = save_review(store, job, position, profile, version, [], now=NOW).eligibility
    assert found.status == Status.eligible and found.decided_by == "server"
    assert "Kalan şart cümleleri sağlanıyor." not in found.reasons


def test_an_unreviewed_announcement_is_judged_without_sorting_its_sentences(monkeypatch):
    """A search judges every row; sorting each row's sentences made it three times slower."""

    def sorted_anyway(*_args):
        raise AssertionError("clauses_to_review called")

    monkeypatch.setattr("kamu_ilan_mcp.eligibility.clauses_to_review", sorted_anyway)
    job = make()
    position = job.positions[0]
    checks = check(extract(job, position), PROFILE, NOW)
    assert final_status(job, position, PROFILE, checks, None).status == Status.maybe


def test_a_table_row_with_an_open_code_is_not_sorted_either(monkeypatch):
    job, position, checks = judged(["3173"])
    expected = final_status(job, position, PROGRAMMER, checks, None)
    assert "Şart cümleleri henüz değerlendirilmedi." in expected.reasons

    def sorted_anyway(*_args):
        raise AssertionError("clauses_to_review called")

    monkeypatch.setattr("kamu_ilan_mcp.eligibility.clauses_to_review", sorted_anyway)
    assert final_status(job, position, PROGRAMMER, checks, None) == expected


# --- the guide sentence is said only where it is true ------------------------

BY_REVIEW = (
    "Kodlar profilinize ve değerlendirmeye göre uyuyor; "
    "kılavuzda bu kuruma özel şart olup olmadığına bakın."
)


@pytest.mark.parametrize(
    ("codes", "given", "status", "note"),
    [
        (["3173"], [("k3173", "not_met")], Status.not_eligible, None),  # the review rejects
        (["3173"], [("k3173", "unknown")], Status.maybe, None),  # a code stays open
        (["3249", "6551"], [("k6551", "unknown")], Status.maybe, None),
        (["3173"], [("k3173", "met")], Status.maybe, BY_REVIEW),
        (["3249", "6551"], [("k6551", "met")], Status.maybe, BY_REVIEW),
        (["3249"], [], Status.maybe, GUIDE),  # the server proves every code
    ],
)
def test_the_guide_sentence_says_how_the_codes_were_met(store, codes, given, status, note):
    job, position, _checks = judged(codes)
    version = text_version_of(job, position)
    saved = save_review(store, job, position, PROGRAMMER, version, answers(*given), now=NOW)
    assert saved.eligibility.status == status
    said = [r for r in saved.eligibility.reasons if r in GUIDE_NOTES]
    assert said == ([note] if note else [])


def test_a_server_rejection_says_nothing_about_the_guide():
    unwilling = PROGRAMMER.model_copy(update={"codes_not_met": ["3249"]})
    job, position, checks = judged(["3249"], unwilling)
    found = final_status(job, position, unwilling, checks, None)
    assert found.status == Status.not_eligible and not set(found.reasons) & set(GUIDE_NOTES)


# --- a person who says they have no KPSS score ----------------------------------

NO_SCORE = Profile(
    educations=[Education(level=EducationLevel.lisans)],
    kpss_none=True,
    general_conditions_confirmed_on=date(2026, 12, 1),
)
NOT_TOLD = NO_SCORE.model_copy(update={"kpss_none": False})


def kamu_ik_row(**details):
    position = Position(
        id="kamu_ik:1#1", title="Büro Personeli", structured=PositionDetails(**details)
    )
    job = Job(
        id="kamu_ik:1",
        source=SourceName.kamu_ik,
        source_key="1",
        institution="Kurum",
        title="Alım",
        official_url="https://example.test",
        positions=[position],
    )
    return job, position


def status_and_checks(job, position, profile):
    checks = check(extract(job, position), profile, NOW)
    found = final_status(job, position, profile, checks, None)
    return found, [c for c in checks if c.verdict == Verdict.not_met]


def test_saying_no_score_is_not_the_same_as_not_telling():
    job, position = kamu_ik_row(kpss_requirement="gerekli", kpss_types=["P3"])
    silent, _ = status_and_checks(job, position, NOT_TOLD)
    assert silent.status == Status.maybe and "kpss" in silent.missing_profile_fields
    told, failed = status_and_checks(job, position, NO_SCORE)
    assert told.status == Status.not_eligible
    assert failed[0].reason.startswith("KPSS puanınız yok; bu kadro için KPSS P3 puanı gerekiyor.")
    assert "kpss" not in told.missing_profile_fields


@pytest.mark.parametrize(
    "details",
    [
        {"kpss_requirement": "gerekmez"},
        {"kpss_requirement": "gerekmez", "kpss_types": ["P3"]},
        {"kpss_requirement": "girmeyen_puani_sayilir", "kpss_types": ["P3"], "kpss_min": 70},
        {"kpss_requirement": "belirtilmemis"},
        {"kpss_requirement": "belirtilmemis", "kpss_types": ["P3"]},
        {"kpss_requirement": "belirsiz", "kpss_min": 70},
        {"kpss_types": ["P3"]},
        {},
    ],
)
def test_no_score_never_rejects_where_the_requirement_is_not_clear(details):
    job, position = kamu_ik_row(**details)
    found, failed = status_and_checks(job, position, NO_SCORE)
    assert found.status != Status.not_eligible and not failed
    assert "kpss" not in found.missing_profile_fields


@pytest.mark.parametrize(
    ("text", "rejected"),
    [
        ("KPSS P3 puan türünden en az 70 puan almış olmak.", True),
        ("KPSS puanı olmayanlar 60 puan almış sayılacaktır.", False),
        ("KPSS sonucu ile ilgili hususlar kılavuzda belirtilmiştir.", False),
    ],
)
def test_no_score_against_an_announcement_sentence(text, rejected):
    job = make(f"1- {text}", parent="")
    found, _ = status_and_checks(job, job.positions[0], NO_SCORE)
    assert (found.status == Status.not_eligible) == rejected


def test_no_score_rejects_a_placement_table_row():
    job, position, checks = judged(
        ["3249"], PROGRAMMER.model_copy(update={"kpss": [], "kpss_none": True})
    )
    found = final_status(job, position, PROGRAMMER, checks, None)
    assert found.status == Status.not_eligible
    assert any("KPSS P93 puanı gerekiyor" in r for r in found.reasons)


def test_a_score_added_later_clears_the_statement():
    later = Profile.model_validate(NO_SCORE.model_dump() | {"kpss": [{"type": "P3", "score": 75}]})
    assert later.kpss_none is False
    # The default is not stored or hashed, so older reviews stay valid.
    assert "kpss_none" not in Profile().model_dump()
    assert Profile.model_validate_json(NO_SCORE.model_dump_json()).kpss_none is True
    assert "KPSS: puanı yok" in describe_profile(NO_SCORE)


@pytest.mark.parametrize(
    ("title", "certificate", "warned"),
    [
        ("Koruma ve Güvenlik Görevlisi (Silahlı)", "Özel güvenlik kimlik kartı (silahsız)", True),
        ("Koruma ve Güvenlik Görevlisi (Silahlı)", "Özel güvenlik kimlik kartı (silahlı)", False),
        ("Güvenlik Görevlisi (Silahlı/Silahsız)", "Silahsız özel güvenlik kimlik kartı", False),
        ("Güvenlik Görevlisi", "Silahsız özel güvenlik kimlik kartı", False),
    ],
)
def test_an_unarmed_card_is_pointed_out_on_an_armed_post(title, certificate, warned):
    job = make("1- Kamu haklarından mahrum bulunmamak.", parent="")
    position = job.positions[0].model_copy(update={"title": title})
    plain = Profile(general_conditions_confirmed_on=date(2026, 12, 1))
    carded = plain.model_copy(update={"certificates": [certificate]})
    without, _ = status_and_checks(job, position, plain)
    found, _ = status_and_checks(job, position, carded)
    assert found.status == without.status
    assert any("silahsız" in r for r in found.reasons) == warned


# --- Answered sentences close their line ----------------------------------------

_OWN = "- Bilgisayar programcılığı önlisans programlarının birinden mezun olmak,"
_OTHER = "- İnşaat teknolojisi önlisans programlarının birinden mezun olmak,"
_BOTH = (
    "a) Öğrenim şartını taşımak ve bu öğrenimle ilgili 2026 yılı KPSS sınavından "
    "asgari puanı almış olmak,"
)
TECHNICIAN = Profile(
    educations=[Education(level=EducationLevel.onlisans, department="Bilgisayar Programcılığı")],
    kpss=[Kpss(type="P93", score=78)],
)


def _table(*lines, departments=("Bilgisayar Programcılığı",)):
    """An official announcement with one Kamu İK row attached to it."""
    job = make("x", parent="\n".join(lines), source=SourceName.sbb)
    row = Position(
        id="kamu_ik:2#1",
        title="Tekniker",
        structured=PositionDetails(education="onlisans", departments=list(departments)),
    )
    return job.model_copy(update={"positions": [row]})


def _education_lines(found):
    return [r for r in found.reasons if "öğrenim şartı olabilecek" in r]


def test_another_rows_programme_closes_once_the_rows_own_is_met(store):
    job = _table(_OWN, _OTHER)
    assert _education_lines(status_of(store, job, TECHNICIAN))
    result = save(store, job, answers(("c1", "met"), ("c2", "not_a_condition")), TECHNICIAN)
    assert not _education_lines(result.eligibility)


@pytest.mark.parametrize(
    ("departments", "own"),
    [((), "met"), (("Bilgisayar Programcılığı",), "not_a_condition")],
)
def test_a_programme_sentence_stays_open_unless_the_rows_own_was_found(store, departments, own):
    job = _table(_OWN, _OTHER, departments=departments)
    result = save(store, job, answers(("c1", own), ("c2", "not_a_condition")), TECHNICIAN)
    assert _education_lines(result.eligibility)


def test_an_unknown_answer_gives_the_only_reason_for_its_sentence(store):
    job = _table(_OWN, _BOTH)
    given = answers(("c1", "met"), ("c2", "unknown"))
    result = save(store, job, given, TECHNICIAN)
    reasons = result.eligibility.reasons
    assert result.eligibility.status == Status.maybe
    assert not _education_lines(result.eligibility)
    assert not [r for r in reasons if "KPSS şartı olabilecek" in r]
    assert [r for r in reasons if _BOTH in r] == [f"gerekçe İlandaki cümle: “{_BOTH}”"]


# --- Faculty posts ---------------------------------------------------------------

_FACULTY = ["39 ÖĞRETİM ÜYESİ ALACAK", "Doçent", "Profesör", "Dr. Öğr. Üyesi", "Prof. Dr."]


def _post(store, title, level):
    job = make("x", parent="Başvurular şahsen yapılır.", source=SourceName.sbb)
    job = job.model_copy(
        update={"positions": [job.positions[0].model_copy(update={"title": title})]}
    )
    profile = Profile(educations=[Education(level=level)])
    return status_of(store, job, profile)


@pytest.mark.parametrize("title", _FACULTY)
@pytest.mark.parametrize("level", [EducationLevel.lise, EducationLevel.onlisans])
def test_a_faculty_post_is_not_for_an_associate_degree_or_less(store, title, level):
    found = _post(store, title, level)
    assert found.status == Status.not_eligible
    assert "doktora" in found.reasons[0]


@pytest.mark.parametrize(
    "title",
    [
        "Öğretim Görevlisi",
        "Öğretim Üyesi Dışındaki Öğretim Elemanı",
        "Profesör Sekreteri",
        "Büro Personeli",
    ],
)
def test_other_academic_wording_is_no_faculty_post(store, title):
    assert _post(store, title, EducationLevel.onlisans).status != Status.not_eligible


@pytest.mark.parametrize("title", _FACULTY)
def test_a_faculty_post_stays_open_from_a_bachelors_degree(store, title):
    assert _post(store, title, EducationLevel.lisans).status != Status.not_eligible


# --- One comparison of programme names ---------------------------------------


def _placement_row(source: SourceName, department: str) -> tuple[Job, Position, Profile]:
    code = "3037"
    text = (
        "Nitelik kodu 3037: Radyoloji, Tıbbi Görüntüleme Teknikleri önlisans programlarının "
        "birinden mezun olmak."
    )
    position = Position(
        id=f"{source.value}:1#202012285",
        title="SAĞLIK TEKNİKERİ",
        codes=[code],
        clauses=[Clause(id=f"k{code}", text=text)],
        structured=PositionDetails(education=EducationLevel.onlisans),
    )
    job = Job(
        id=f"{source.value}:1",
        source=source,
        source_key="1",
        institution="SAĞLIK BAKANLIĞI",
        title="Alım",
        official_url="https://osym.gov.tr/",
        positions=[position],
    )
    profile = Profile(
        educations=[Education(level=EducationLevel.onlisans, department=department)],
        kpss=[Kpss(type="P93", score=76.5)],
    )
    return job, position, profile


def _code_check(job: Job, position: Position, profile: Profile):
    checks = check(extract(job, position), profile, datetime(2026, 12, 24, tzinfo=ISTANBUL))
    return checks, next(c for c in checks if code_of(c.condition) == "3037")


@pytest.mark.parametrize(
    "department", ["Tıbbi Görüntüleme", "tıbbi görüntüleme teknikerliği", "Tibbi Goruntuleme"]
)
def test_a_placement_code_is_met_by_the_programme_without_its_ending(department):
    job, position, profile = _placement_row(SourceName.osym, department)
    checks, found = _code_check(job, position, profile)
    assert found.verdict == Verdict.met
    note = "Diplomanızdaki program adının “Tıbbi Görüntüleme Teknikleri” olduğunu kontrol edin."
    assert note in found.reason
    assert not unlisted_department(checks)
    result = final_status(job, position, profile, checks, None)
    assert result.status == Status.maybe
    assert any(note in r for r in result.reasons)


def test_the_exact_programme_name_needs_no_note():
    job, position, profile = _placement_row(SourceName.osym, "Tıbbi Görüntüleme Teknikleri")
    _, found = _code_check(job, position, profile)
    assert found.verdict == Verdict.met and "kontrol edin" not in found.reason


@pytest.mark.parametrize(
    "source, department",
    [
        (SourceName.sbb, "Tıbbi Görüntüleme"),
        (SourceName.osym, "Tıbbi Laboratuvar"),
        (SourceName.osym, "Görüntüleme"),
    ],
)
def test_other_ads_and_other_programmes_keep_the_strict_comparison(source, department):
    job, position, profile = _placement_row(source, department)
    _, found = _code_check(job, position, profile)
    assert found.verdict == Verdict.unknown


def test_explaining_a_code_says_which_name_to_check():
    _, _, profile = _placement_row(SourceName.osym, "Tıbbi Görüntüleme")
    book = CodeBook(
        round="KPSS-2026/2",
        codes={
            "3037": QualificationCode(
                code="3037",
                text="Radyoloji, Tıbbi Görüntüleme Teknikleri önlisans programlarının birinden "
                "mezun olmak.",
                level="onlisans",
            )
        },
    )
    fit = codes_fit(["3037"], book, profile, datetime(2026, 12, 24, tzinfo=ISTANBUL))
    assert fit.met == ["3037"]
    assert "kontrol edin" in fit_line(fit)


# --- A post title for one gender ----------------------------------------------


def _titled(title: str, gender: str | None):
    position = Position(id="sbb:1#1", title=title, clauses=[])
    job = Job(
        id="sbb:1",
        source=SourceName.sbb,
        source_key="1",
        institution="BELEDİYE",
        title="Alım",
        official_url="https://sbb.gov.tr/",
        positions=[position],
    )
    profile = Profile(gender=gender)
    checks = check(extract(job, position), profile, datetime(2026, 12, 24, tzinfo=ISTANBUL))
    return final_status(job, position, profile, checks, None)


@pytest.mark.parametrize(
    "title, excluded",
    [
        ("Koruma ve Güvenlik Görevlisi (Erkek)", "female"),
        ("KORUMA VE GÜVENLİK GÖREVLİSİ- KADIN", "male"),
        ("Temizlik Personeli (BAYAN)", "male"),
        ("KORUMA VE GÜVENLİK GÖREVLİSİ (ERKEK- SİLAHLI)", "female"),
        ("Destek Personeli (Temizlik Hizmetleri - Erkek)", "female"),
        ("Geçici Personel - Kadın VEFA Saha Temizlik Görevlisi", "male"),
    ],
)
def test_a_title_for_one_gender_is_a_condition_of_the_row(title, excluded):
    other = "male" if excluded == "female" else "female"
    result = _titled(title, excluded)
    assert result.status == Status.not_eligible
    assert f"Yalnız {'erkek' if other == 'male' else 'kadın'} adaylar" in result.reasons[0]
    assert _titled(title, other).status != Status.not_eligible
    unknown = _titled(title, None)
    assert unknown.status == Status.maybe and "gender" in unknown.missing_profile_fields


@pytest.mark.parametrize(
    "title",
    [
        "Destek Personeli (Kadın/Erkek)",
        "Hemşire - Kadın Doğum Servisi",
        "Memur (Erkek Yurdu)",
        "Sosyal Çalışmacı - Kadın ve Aile Hizmetleri",
        "Kadın Doğum Uzmanı",
    ],
)
def test_other_titles_state_no_gender(title):
    assert "gender" not in _titled(title, None).missing_profile_fields
    assert _titled(title, "male").status != Status.not_eligible
    assert _titled(title, "female").status != Status.not_eligible
