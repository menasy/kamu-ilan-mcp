"""What a search may list. The sentences were labelled by hand, before the rules were
written, after the wording of real announcements (the announcements themselves are not
copied into the repository)."""

import pytest

from kamu_ilan_mcp.fitting import (
    demands,
    faculty_post,
    holds,
    other_level,
    title_needs,
    title_programmes,
    unskilled,
)
from kamu_ilan_mcp.models import AlesScore, Experience, Language, Position, Profile

NOBODY = Profile()

REQUIRED = {
    "licence": [
        "En az (B) sınıfı sürücü belgesine sahip olmak.",
        "a) B sınıfı ehliyete sahip olmak,",
        "-Enaz(B)sınıfısürücübelgesinesahipolmak.",
        "Sürücü belgesi sahibi olmak zorunludur.",
    ],
    "certificate": [
        "MEB onaylı bilgisayar işletmenliği sertifikasına sahip olmak.",
        "Özel güvenlik görevlisi kimlik kartına sahip olmak.",
        "CompTIA Security+ veya CEH sertifikalarından en az birine sahip olmak.",
        "İş makinesi operatör belgesine sahip olmak.",
        "Mesleki yeterlilik belgesine sahip olduğunu belgelemek.",
        "Adayların SRC belgesi bulunması gerekmektedir.",
        "Geçerli bir pilot lisansı (CPL, PPL veya ATPL) sahibi olmak gerekir.",
    ],
    "weapon": [
        "Silah taşımasına engel bir durumu olmamak ve silah ruhsatına sahip olmak.",
    ],
    "experience": [
        "Yazılım geliştirme alanında en az 5 yıl mesleki tecrübeye sahip olmak.",
        "Alanında en az üç yıl deneyimli olduğunu belgelendirmek.",
        "Linux sistem yönetimi konusunda bilgi ve tecrübe sahibi olmak.",
        "En az beş yıl mesleki deneyime sahip olduğunu e-Devlet üzerinden belgelemek.",
        "Kubernetes (tercihen Rancher) konusunda tecrübe sahibi olmak.",
    ],
    "language": [
        "YDS'den en az 70 puan almış olmak.",
        "Yabancı Dil Bilgisi Seviye Tespit Sınavından en az (C) düzeyinde puan almak.",
    ],
    "ales": ["ALES'ten en az 70 puan almış olmak."],
}

NOT_REQUIRED = [
    # preferred
    "Tercihen Cisco sertifikasına sahip olmak.",
    "Sürücü belgesine sahip olmak tercih sebebidir.",
    "B sınıfı ehliyeti olanlar tercih edilecektir.",
    "İngilizce bilmek ve deneyimli olmak tercih nedenidir.",
    "Tercihen veri tabanı izleme tecrübesine sahip olmak.",
    # collected when applying or on appointment
    "Sürücü belgesi fotokopisi.",
    "Kimlik kartı veya ehliyet fotokopisi ile başvurulacaktır.",
    "(Varsa) Sertifika ve hizmet belgeleri sisteme yüklenecektir.",
    "Sağlık raporu, adli sicil belgesi ve diploma örneği teslim edilecektir.",
    "Sağlık Sertifikası sözlü sınav aşamasında istenecektir.",
    "İlan şartına bağlı olarak istenen belgeler sisteme eklenecektir.",
    "KPSS sonuç belgesi ve mezuniyet belgesi e-Devlet üzerinden otomatik gelecektir.",
    "Yabancı Dil Belgesi (YDS veya muadili) aslı ya da onaylı örneği.",
    # not a requirement at all
    "Adaylar sınava kimlik kartı veya sürücü belgesi ile gelmek zorundadır.",
    "Adayların sınav yerinde nüfus cüzdanı veya ehliyet ile hazır bulunmaları gerekir.",
    "Geçerli kimlik kartı olmayanlar sınava giremez, kimlik kartı bulunması zorunludur.",
    "Sözlü sınavda adayın mesleki tecrübe ve bilgi birikimi puanlanacaktır.",
    "Puanların eşit olması halinde YDS puanı yüksek olan öncelikli sayılmak üzere alınacaktır.",
    "Sivil havacılık talimatına göre sınıf 3 sağlık sertifikası almak gerekir.",
    "İlanda sertifika istenmiş ise bu belgenin de eklenmesi gerekmektedir.",
    "Sahip oldukları diploma, sertifika ve kurs belgesi dikkate alınarak sınıflandırılır.",
    # an alternative the person may meet
    "İktisat bölümü mezunu olmak veya muhasebe sertifikasına sahip olmak.",
    # asks nothing
    "Sertifika şartı aranmaz.",
    "Giriş sınavında başarılı olanlara atama belgesi düzenlenecektir.",
    "Adayların T.C. vatandaşı olması gerekmektedir.",
]


@pytest.mark.parametrize(("kind", "sentence"), [(k, s) for k, v in REQUIRED.items() for s in v])
def test_a_required_document_is_read(kind, sentence):
    found = demands(sentence)
    assert kind in [need.kind for need in found], found
    assert not any(holds(need, NOBODY) for need in found)


@pytest.mark.parametrize("sentence", NOT_REQUIRED)
def test_preferred_or_collected_papers_leave_nobody_out(sentence):
    assert demands(sentence) == []


def _one(sentence):
    (found,) = demands(sentence)
    return found


def test_a_recorded_document_is_held():
    b = Profile(driving_licences=["B"])
    assert holds(_one("En az (B) sınıfı sürücü belgesine sahip olmak."), b)
    assert not holds(_one("(E) sınıfı sürücü belgesine sahip olmak."), b)
    assert holds(_one("(C) veya (E) sınıfı ehliyete sahip olmak."), Profile(driving_licences=["E"]))
    guard = Profile(certificates=["Silahlı özel güvenlik kimlik kartı"])
    assert holds(_one("Özel güvenlik görevlisi kimlik kartına sahip olmak."), guard)
    other = Profile(certificates=["Bilgisayar işletmenliği"])
    assert holds(_one("Bilgisayar işletmenliği sertifikasına sahip olmak."), other)
    assert not holds(_one("Özel güvenlik görevlisi kimlik kartına sahip olmak."), other)
    five = _one("En az 5 yıl mesleki tecrübeye sahip olmak.")
    assert holds(five, Profile(experience=[Experience(field="yazılım", years=6)]))
    assert not holds(five, Profile(experience=[Experience(field="yazılım", years=2)]))
    yds = _one("YDS'den en az 70 puan almış olmak.")
    assert holds(yds, Profile(languages=[Language(name="İngilizce", exam="YDS", score=80)]))
    assert not holds(yds, Profile(languages=[Language(name="İngilizce", exam="YDS", score=60)]))
    ales = _one("ALES'ten en az 70 puan almış olmak.")
    assert holds(ales, Profile(ales=[AlesScore(score=75)]))


@pytest.mark.parametrize(
    ("title", "kind"),
    [
        ("Şoför (Yük taşıma)", "licence"),
        ("DESTEK PERSONELİ (ŞOFÖR) - ERKEK", "licence"),
        ("Makine Bakım Onarımcısı (Ekskavatör Operatörü)", "certificate"),
        ("Koruma ve Güvenlik Görevlisi (Silahlı) - Kadın", "certificate"),
        ("Usta Gemici", "certificate"),
        ("Yüzme Eğitmeni", "certificate"),
        ("Kepçe Operatörü", "certificate"),
        ("GEMİ ADAMI", "certificate"),
    ],
)
def test_a_title_that_cannot_be_worked_without_a_document(title, kind):
    assert kind in [need.kind for need in title_needs(title)]


@pytest.mark.parametrize(
    "title",
    [
        "Bilgi Güvenliği Uzmanı",
        "Büro Personeli",
        "Veri Merkezi Operatörü",
        "İş Güvenliği Uzmanı",
        "Yemek Dağıtım Elemanı (Kepçeci)",
    ],
)
def test_a_title_that_names_no_document(title):
    assert title_needs(title) == []


@pytest.mark.parametrize(
    ("title", "programme"),
    [
        ("Psikolog (Kadın/Erkek)", "psikoloji"),
        ("İnşaat Mühendisi", "insaat muhendisligi"),
        ("Sözleşmeli Mühendis (Gıda Mühendisi)", "gida muhendisligi"),
        ("Gıda Mühendisliği Lisans Programı", "gida muhendisligi"),
        ("Hemşire", "hemsirelik"),
        ("AVUKAT", "hukuk"),
        ("Mimar (2)", "mimarlik"),
        ("M-1 KODLU MÜHENDİS (LİSANS-ERKEK/KADIN)", "makine muhendisligi"),
        ("Kısmi Süreli İşyeri Hekimi", "tip"),
    ],
)
def test_a_profession_asks_its_department(title, programme):
    assert programme in title_programmes(title)


@pytest.mark.parametrize(
    "title",
    [
        "Büro Personeli",
        "Sistem ve Ağ Uzmanı (3513.06)",
        "KIDEMLİ DEVOPS UZMANI VE SİSTEM MİMARI",
        "Hemşire Yardımcısı",
        "Yönetim Bilişim Sistemleri Uzmanı (2511.06)",
        "Komiser Yardımcısı (Mühendislik Fakültesi)",
    ],
)
def test_other_titles_ask_no_department(title):
    assert title_programmes(title) == ()


@pytest.mark.parametrize(
    "title",
    [
        "Temizlik Elemanı",
        "BEDEN İŞÇİSİ (GENEL)",
        "Destek Personeli (Aşçı)",
        "GARSON",
        "İnşaat İşçisi",
        "Taş Duvarcı - İnşaat",
        "Kat Hizmetleri Elemanı",
        "Klinik Destek Elemanı (Hastane)",
    ],
)
def test_unskilled_work(title):
    assert unskilled(title)


@pytest.mark.parametrize("title", ["Büro Personeli", "Memur", "Aşçılık Öğretim Görevlisi"])
def test_not_unskilled_work(title):
    assert not unskilled(title)


@pytest.mark.parametrize(
    "title", ["Profesör", "Doçent", "Doktor Öğretim Üyesi", "6 ÖĞRETİM ÜYESİ ALACAK"]
)
def test_a_faculty_post_asks_a_doctorate(title):
    assert faculty_post(title)


@pytest.mark.parametrize(
    "title", ["Araştırma Görevlisi", "Öğretim Görevlisi", "Profesör Sekreteri"]
)
def test_not_a_faculty_post(title):
    assert not faculty_post(title)


def test_a_level_written_into_the_title():
    def below(title, level):
        position = Position(id="x", title=title)
        return other_level(position, [], [level], has_text=True)

    assert below("DP-1 KODLU DESTEK PERSONELİ (ORTAÖĞRETİM-ERKEK)", "lisans")
    assert not below("Destek Personeli (Lisans / Ön Lisans)", "lisans")
    assert not below("Büro Personeli", "lisans")
