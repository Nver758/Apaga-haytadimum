-- ԱՊԱԳԱ հայտերի համակարգ — սկզբնական կառուցվածք
-- Ժամանակները պահվում են UTC ISO-8601 տեքստով։

CREATE TABLE settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  updated_by INTEGER
);

CREATE TABLE page_content (
  slug TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  version INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL,
  updated_by INTEGER
);

CREATE TABLE page_content_history (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL,
  version INTEGER NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  saved_at TEXT NOT NULL,
  saved_by INTEGER
);

CREATE TABLE universities (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  active INTEGER NOT NULL DEFAULT 1,
  sort INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE specialties (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  synonyms TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','disabled','archived')),
  sort INTEGER NOT NULL DEFAULT 0,
  source_note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE intakes (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  year INTEGER NOT NULL,
  academic_year TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','scheduled','open','closed','archived')),
  opens_at TEXT,
  closes_at TEXT,
  settings_json TEXT NOT NULL DEFAULT '{}',
  current_rule_version_id INTEGER,
  current_form_version_id INTEGER,
  data_version INTEGER NOT NULL DEFAULT 0,
  pii_purged_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE intake_specialties (
  intake_id INTEGER NOT NULL REFERENCES intakes(id),
  specialty_id INTEGER NOT NULL REFERENCES specialties(id),
  active INTEGER NOT NULL DEFAULT 1,
  quota INTEGER,
  sort INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (intake_id, specialty_id)
);

CREATE TABLE rule_versions (
  id INTEGER PRIMARY KEY,
  intake_id INTEGER NOT NULL REFERENCES intakes(id),
  version INTEGER NOT NULL,
  settings_json TEXT NOT NULL,
  specialties_json TEXT NOT NULL,
  window_json TEXT NOT NULL,
  published_at TEXT NOT NULL,
  published_by INTEGER,
  UNIQUE (intake_id, version)
);

CREATE TABLE form_versions (
  id INTEGER PRIMARY KEY,
  intake_id INTEGER NOT NULL REFERENCES intakes(id),
  version INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','superseded')),
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  published_at TEXT,
  published_by INTEGER,
  UNIQUE (intake_id, version)
);

CREATE TABLE fields (
  id INTEGER PRIMARY KEY,
  form_version_id INTEGER NOT NULL REFERENCES form_versions(id),
  field_key TEXT NOT NULL,
  section TEXT NOT NULL,
  sort INTEGER NOT NULL DEFAULT 0,
  label TEXT NOT NULL,
  question TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',
  instruction TEXT NOT NULL DEFAULT '',
  example TEXT NOT NULL DEFAULT '',
  ftype TEXT NOT NULL,
  required INTEGER NOT NULL DEFAULT 0,
  enabled INTEGER NOT NULL DEFAULT 1,
  min_len INTEGER, max_len INTEGER,
  min_val REAL, max_val REAL,
  options_json TEXT NOT NULL DEFAULT '[]',
  condition_json TEXT NOT NULL DEFAULT '{}',
  error_text TEXT NOT NULL DEFAULT '',
  consent_type TEXT,
  UNIQUE (form_version_id, field_key)
);

CREATE TABLE applicants (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  verified_at TEXT,
  notice_ack_at TEXT,
  anonymized_at TEXT,
  is_test INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE otp_codes (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL,
  code_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  consumed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_otp_email ON otp_codes(email, created_at);

CREATE TABLE staff (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('reviewer','manager','admin')),
  intake_scope_json TEXT,
  totp_secret TEXT,
  totp_enabled INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE sessions (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('applicant','staff','staff_pending2fa')),
  subject_id INTEGER NOT NULL,
  csrf TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  last_seen TEXT NOT NULL
);

CREATE TABLE rate_limits (
  bucket TEXT NOT NULL,
  window_start TEXT NOT NULL,
  count INTEGER NOT NULL,
  PRIMARY KEY (bucket, window_start)
);

CREATE TABLE counters (
  name TEXT PRIMARY KEY,
  value INTEGER NOT NULL
);

CREATE TABLE applications (
  id INTEGER PRIMARY KEY,
  intake_id INTEGER NOT NULL REFERENCES intakes(id),
  applicant_id INTEGER NOT NULL REFERENCES applicants(id),
  number TEXT UNIQUE,
  status TEXT NOT NULL DEFAULT 'draft',
  public_status_text TEXT NOT NULL DEFAULT '',
  form_version_id INTEGER NOT NULL REFERENCES form_versions(id),
  rule_version_id INTEGER REFERENCES rule_versions(id),
  revision INTEGER NOT NULL DEFAULT 0,
  answers_json TEXT NOT NULL DEFAULT '{}',
  draft_json TEXT NOT NULL DEFAULT '{}',
  draft_saved_at TEXT,
  draft_seq INTEGER NOT NULL DEFAULT 0,
  -- զտման համար դուրս բերված դաշտեր
  first_name TEXT, last_name TEXT, email TEXT, phone TEXT,
  university TEXT, specialty_id INTEGER, specialty_official TEXT,
  study_form TEXT, course INTEGER,
  gpa_raw TEXT, gpa_scale TEXT, gpa_period TEXT,
  equivalence_status TEXT NOT NULL DEFAULT 'pending',
  submit_key TEXT UNIQUE,
  submitted_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  anonymized_at TEXT,
  is_test INTEGER NOT NULL DEFAULT 0,
  UNIQUE (intake_id, applicant_id)
);
CREATE INDEX idx_app_intake_status ON applications(intake_id, status);

CREATE TABLE application_revisions (
  id INTEGER PRIMARY KEY,
  application_id INTEGER NOT NULL REFERENCES applications(id),
  revision INTEGER NOT NULL,
  form_version_id INTEGER NOT NULL,
  answers_json TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('applicant','staff','system')),
  actor_id INTEGER,
  reason TEXT NOT NULL DEFAULT '',
  info_request_id INTEGER,
  created_at TEXT NOT NULL,
  UNIQUE (application_id, revision)
);

CREATE TABLE attachments (
  id INTEGER PRIMARY KEY,
  application_id INTEGER NOT NULL REFERENCES applications(id),
  field_key TEXT NOT NULL,
  ordinal INTEGER NOT NULL DEFAULT 0,
  orig_name TEXT NOT NULL,
  storage_key TEXT NOT NULL,
  preview_key TEXT,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  mime TEXT NOT NULL,
  kind TEXT NOT NULL,
  pages INTEGER,
  scan_status TEXT NOT NULL DEFAULT 'pending' CHECK (scan_status IN ('pending','clean','infected','error','dev_unscanned')),
  state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','submitted','replaced','deleted')),
  revision_added INTEGER,
  revision_removed INTEGER,
  info_request_id INTEGER,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_att_app ON attachments(application_id, field_key, ordinal);

CREATE TABLE consents (
  id INTEGER PRIMARY KEY,
  application_id INTEGER NOT NULL REFERENCES applications(id),
  consent_type TEXT NOT NULL,
  text_version INTEGER NOT NULL,
  text_snapshot TEXT NOT NULL,
  accepted INTEGER NOT NULL,
  accepted_at TEXT NOT NULL,
  revision INTEGER NOT NULL
);

CREATE TABLE review_notes (
  id INTEGER PRIMARY KEY,
  application_id INTEGER NOT NULL REFERENCES applications(id),
  staff_id INTEGER NOT NULL,
  body TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE status_history (
  id INTEGER PRIMARY KEY,
  application_id INTEGER NOT NULL REFERENCES applications(id),
  from_status TEXT, to_status TEXT NOT NULL,
  public_text TEXT NOT NULL DEFAULT '',
  internal_reason TEXT NOT NULL DEFAULT '',
  staff_id INTEGER,
  created_at TEXT NOT NULL
);

CREATE TABLE info_requests (
  id INTEGER PRIMARY KEY,
  application_id INTEGER NOT NULL REFERENCES applications(id),
  field_keys_json TEXT NOT NULL,
  message TEXT NOT NULL,
  due_at TEXT,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','closed')),
  created_by INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  answered_at TEXT,
  draft_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE outbox (
  id INTEGER PRIMARY KEY,
  event_id TEXT NOT NULL UNIQUE,
  dedupe_key TEXT UNIQUE,
  channel TEXT NOT NULL CHECK (channel IN ('excel','telegram','email','scan','telegram_delete')),
  kind TEXT NOT NULL,
  application_id INTEGER,
  intake_id INTEGER,
  revision INTEGER,
  payload_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','in_progress','done','temp_error','failed','uncertain','cancelled','not_configured')),
  attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TEXT NOT NULL,
  lease_until TEXT,
  last_error TEXT,
  external_ref_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  done_at TEXT
);
CREATE INDEX idx_outbox_due ON outbox(status, next_attempt_at);
CREATE INDEX idx_outbox_app ON outbox(application_id);

CREATE TABLE excel_artifacts (
  id INTEGER PRIMARY KEY,
  scope TEXT NOT NULL,             -- 'intake:<id>' կամ 'all'
  intake_id INTEGER,
  storage_key TEXT NOT NULL,
  data_version INTEGER NOT NULL,
  export_version INTEGER NOT NULL,
  row_count INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  generated_at TEXT NOT NULL,
  is_current INTEGER NOT NULL DEFAULT 0,
  purged INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_excel_scope ON excel_artifacts(scope, is_current);

CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY,
  actor_type TEXT NOT NULL,
  actor_id INTEGER,
  action TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '',
  details_json TEXT NOT NULL DEFAULT '{}',
  ip TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_audit_target ON audit_log(target);
