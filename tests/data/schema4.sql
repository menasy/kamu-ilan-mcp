-- Written by the v0.3.0 tag's store.py; synthetic data.
BEGIN TRANSACTION;
CREATE TABLE aliases (id TEXT PRIMARY KEY, merged_id TEXT NOT NULL);
CREATE TABLE code_books (round TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE cooldowns (source TEXT PRIMARY KEY, until TEXT NOT NULL);
CREATE TABLE enabled_sources (name TEXT PRIMARY KEY);
CREATE TABLE goals (id TEXT PRIMARY KEY, data TEXT NOT NULL);
INSERT INTO "goals" VALUES('g1','{"id":"g1","name":"Temizlik","active":true,"education_indexes":null,"filters":[{"id":"b0c664g2d3209","field":"province","op":"in","values":["Ankara"],"effect":"must","active":true,"include_unknown":false,"group":null}],"sort":"best","limit":10,"show_not_eligible":false}');
INSERT INTO "goals" VALUES('g2','{"id":"g2","name":"İkinci","active":true,"education_indexes":null,"filters":[],"sort":"best","limit":10,"show_not_eligible":false}');
CREATE TABLE jobs (
        id TEXT PRIMARY KEY, source TEXT NOT NULL, source_key TEXT NOT NULL,
        fingerprint TEXT NOT NULL, published TEXT, closes_at TEXT,
        cancelled INTEGER NOT NULL, fetched_at TEXT NOT NULL,
        misses INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, tried_at TEXT,
        UNIQUE (source, source_key));
INSERT INTO "jobs" VALUES('kariyer_kapisi:1','kariyer_kapisi','1','f1',NULL,NULL,0,'2026-12-24T12:00:00+03:00',0,'{"id":"kariyer_kapisi:1","source":"kariyer_kapisi","source_key":"1","institution":"Örnek Belediyesi","title":"Temizlik görevlisi","job_type":null,"institution_type":null,"application_methods":[],"application_url":null,"published":null,"opens_at":null,"closes_at":null,"close_time_known":false,"official_url":"https://kariyerkapisi.gov.tr/IlanDetay?i=1","official_search_title":null,"text":"","clauses":[],"positions":[{"id":"kariyer_kapisi:1#1","title":"Temizlik görevlisi","count":null,"places":{"provinces":[],"districts":[],"nationwide":false,"unknown":true},"text":"","clauses":[],"structured":{"provinces":[],"education":null,"kpss_requirement":null,"kpss_types":[],"kpss_min":null,"age_min":null,"age_max":null,"gender":null,"licences":[],"experience_required":null,"experience_years":null,"residence":null,"departments":[],"language_min":null,"ales":null,"military":null,"duration":null,"quota_type":null},"codes":[],"osym_code":null,"borrowed_job_type":null}],"cancelled":false,"text_status":"ok","fingerprint":"f1","fetched_at":"2026-12-24T12:00:00+03:00","code_round":null,"missing":false}',0,'2026-12-24T12:00:00+03:00');
CREATE TABLE lease (
        id INTEGER PRIMARY KEY CHECK (id = 1), owner TEXT NOT NULL, expires_at REAL NOT NULL);
CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL);
INSERT INTO "profile" VALUES(1,'{"educations":[{"level":"onlisans","department":"Bilgisayar Programcılığı","graduated_on":null}],"kpss":[],"birth_date":null,"residence_province":"Ankara","residence_district":null,"residence_since":null,"gender":null,"military_status":null,"driving_licences":[],"languages":[],"ales":[],"experience":[],"certificates":[],"disability":null,"former_convict":null,"general_conditions_confirmed_on":null,"facts":{"not":"eski bilgi","Fakülte (onlisans: Bilgisayar Programcılığı)":"Uygulamalı Bilimler"},"codes":[],"codes_not_met":[]}');
CREATE TABLE reviews (
        position_id TEXT NOT NULL, profile_hash TEXT NOT NULL, text_version TEXT NOT NULL,
        data TEXT NOT NULL, PRIMARY KEY (position_id, profile_hash, text_version));
INSERT INTO "reviews" VALUES('kariyer_kapisi:1#1','h','v','{"position_id":"kariyer_kapisi:1#1","profile_hash":"h","text_version":"v","answers":[],"saved_at":null}');
CREATE TABLE seen (job_id TEXT PRIMARY KEY, seen_at TEXT NOT NULL);
INSERT INTO "seen" VALUES('kariyer_kapisi:1','2026-12-24T12:00:00+03:00');
CREATE TABLE shrinks (source TEXT PRIMARY KEY, since TEXT NOT NULL);
CREATE TABLE sources (
        name TEXT PRIMARY KEY, ok INTEGER NOT NULL, error TEXT, last_attempt TEXT NOT NULL,
        last_success TEXT, unread INTEGER NOT NULL);
CREATE TABLE tracking (
        job_id TEXT PRIMARY KEY, state TEXT NOT NULL, note TEXT NOT NULL,
        updated_at TEXT NOT NULL, deadline TEXT, cancelled INTEGER NOT NULL);
INSERT INTO "tracking" VALUES('kariyer_kapisi:1','saved','eski not','2026-12-24T12:00:00+03:00',NULL,0);
COMMIT;
PRAGMA user_version=4;
