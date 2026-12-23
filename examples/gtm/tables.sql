-- Draft Postgres sketch. All ids are local keys. No extension is required.
-- citext is optional; lower() checks below keep addresses normalized without it.
-- PRIMARY_DOMAIN is stored as the referenced Domain.name here. A production
-- domain table may hold the same key beside the SEO and AI-visibility graph.
-- Field choices are derivations. Keep the source and rule for every chosen field.
-- Names and contact values on person and organization are chosen values; vendor
-- lifecycle stage, owner, score and channel stay in source_record.raw.

CREATE TABLE source_record (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- implementation
    source_system text NOT NULL CHECK (source_system IN ('hubspot', 'salesforce', 'pipedrive', 'dynamics365', 'zoho', 'close', 'attio', 'apollo', 'smartlead', 'zoominfo', 'fullenrich', 'millionverifier', 'vayne', 'other')), -- xeo:sourceSystem
    tenant_id text NOT NULL CHECK (tenant_id <> '' AND position(':' in tenant_id) = 0), -- implementation
    object_type text NOT NULL CHECK (object_type <> '' AND position(':' in object_type) = 0), -- implementation
    record_id text NOT NULL CHECK (record_id <> ''), -- implementation
    source_record_ref text GENERATED ALWAYS AS (source_system || ':' || tenant_id || ':' || object_type || ':' || record_id) STORED UNIQUE, -- xeo:sourceRecordRef
    raw jsonb NOT NULL, -- implementation
    fetched_at timestamptz NOT NULL, -- implementation
    enriched_at timestamptz -- xeo:enrichedAt
);

CREATE TABLE person (
    id text PRIMARY KEY, -- implementation
    given_name text, -- xeo:givenName
    family_name text, -- xeo:familyName
    person_name text, -- xeo:personName
    job_title text -- xeo:jobTitle
);

CREATE TABLE organization (
    id text PRIMARY KEY, -- implementation
    name text, -- xeo:name
    primary_domain text UNIQUE CHECK (primary_domain = lower(primary_domain) AND primary_domain NOT IN ('gmail.com', 'yahoo.com', 'outlook.com', 'hotmail.com')) -- xeo:primaryDomain
);

-- Several addresses per person, with at most one primary address.
CREATE TABLE person_email (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- implementation
    person_id text NOT NULL REFERENCES person(id), -- implementation
    email_address text NOT NULL CHECK (email_address = lower(email_address) AND email_address ~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$' AND email_address <> 'email_not_unlocked@domain.com'), -- xeo:emailAddress
    is_primary boolean NOT NULL DEFAULT false, -- implementation
    verification_status text CHECK (verification_status IN ('verified', 'catch_all', 'unverified', 'invalid', 'unavailable')), -- xeo:emailVerificationStatus
    verified_at timestamptz, -- xeo:emailVerifiedAt
    UNIQUE (person_id, email_address)
);
CREATE UNIQUE INDEX person_primary_email ON person_email(person_id) WHERE is_primary;

-- The network is the host, not a vendor taxonomy. One profile per party/network.
CREATE TABLE party_profile_url (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- implementation
    person_id text REFERENCES person(id), -- implementation
    organization_id text REFERENCES organization(id), -- implementation
    network_host text NOT NULL CHECK (network_host = lower(network_host)), -- implementation
    profile_url text NOT NULL CHECK (profile_url ~ '^https://[^/?#]+(/[^?#]*[^/?#])?$' AND split_part(split_part(profile_url, '://', 2), '/', 1) = network_host), -- xeo:profileUrl
    CHECK ((person_id IS NOT NULL) <> (organization_id IS NOT NULL))
);
CREATE UNIQUE INDEX person_network_profile ON party_profile_url(person_id, network_host) WHERE person_id IS NOT NULL;
CREATE UNIQUE INDEX organization_network_profile ON party_profile_url(organization_id, network_host) WHERE organization_id IS NOT NULL;

CREATE TABLE membership (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- implementation
    person_id text NOT NULL REFERENCES person(id), -- implementation
    organization_id text NOT NULL REFERENCES organization(id), -- xeo:memberOf
    job_title text, -- xeo:jobTitle
    started_at timestamptz, -- xeo:startedAt
    ended_at timestamptz, -- xeo:endedAt
    CHECK (ended_at IS NULL OR started_at IS NULL OR ended_at >= started_at)
);

CREATE TABLE refers_to (
    source_record_id bigint PRIMARY KEY REFERENCES source_record(id), -- implementation
    person_id text REFERENCES person(id), -- xeo:refersTo
    organization_id text REFERENCES organization(id), -- xeo:refersTo
    method text NOT NULL, -- xeo:method
    confidence double precision CHECK (confidence BETWEEN 0 AND 1), -- xeo:confidence
    resolved_at timestamptz NOT NULL, -- implementation
    CHECK ((person_id IS NOT NULL) <> (organization_id IS NOT NULL))
);

-- At most one current choice per field. An implementation can retain revisions
-- in a history table. The rule may use source precedence or the record's time.
CREATE TABLE field_choice (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- implementation
    person_id text REFERENCES person(id), -- implementation
    organization_id text REFERENCES organization(id), -- implementation
    field_name text NOT NULL, -- implementation
    source_record_id bigint NOT NULL REFERENCES source_record(id), -- implementation
    chosen_at timestamptz NOT NULL, -- implementation
    rule text NOT NULL, -- xeo:method
    CHECK ((person_id IS NOT NULL) <> (organization_id IS NOT NULL))
);
CREATE UNIQUE INDEX person_field_choice ON field_choice(person_id, field_name) WHERE person_id IS NOT NULL;
CREATE UNIQUE INDEX organization_field_choice ON field_choice(organization_id, field_name) WHERE organization_id IS NOT NULL;

CREATE TABLE touchpoint (
    id text PRIMARY KEY, -- implementation
    source_record_id bigint REFERENCES source_record(id), -- implementation
    source_record_ref text NOT NULL UNIQUE CHECK (id = source_record_ref), -- xeo:sourceRecordRef
    source_system text NOT NULL CHECK (source_system IN ('hubspot', 'salesforce', 'pipedrive', 'dynamics365', 'zoho', 'close', 'attio', 'apollo', 'smartlead', 'zoominfo', 'fullenrich', 'millionverifier', 'vayne', 'other')), -- xeo:sourceSystem
    person_id text REFERENCES person(id), -- xeo:touchOf
    organization_id text REFERENCES organization(id), -- xeo:touchOf
    touch_type text CHECK (touch_type IN ('ad_click', 'ad_view', 'call', 'chat', 'email', 'email_click', 'email_open', 'email_reply', 'form', 'meeting', 'offline', 'other', 'social_message', 'text_message', 'visit')), -- xeo:touchType
    touch_direction text CHECK (touch_direction IN ('outbound', 'inbound')), -- xeo:touchDirection
    occurred_at timestamptz NOT NULL, -- xeo:occurredAt
    outreach_sequence_ref text, -- xeo:outreachSequenceRef
    outreach_step integer CHECK (outreach_step >= 1), -- xeo:outreachStep
    reply_category text CHECK (reply_category IN ('interested', 'meeting_request', 'information_request', 'not_interested', 'out_of_office', 'wrong_person', 'do_not_contact', 'other')), -- xeo:replyCategory
    outcome_judged_by text CHECK (outcome_judged_by IN ('person', 'rule', 'ai')), -- xeo:outcomeJudgedBy
    CHECK ((person_id IS NOT NULL) <> (organization_id IS NOT NULL)),
    CHECK (reply_category IS NULL OR (touch_direction IS NOT NULL AND touch_direction = 'inbound'))
);

-- New choices are inserts. A replay uses the event id and ON CONFLICT DO NOTHING.
CREATE TABLE consent (
    id text PRIMARY KEY, -- implementation
    person_id text REFERENCES person(id), -- xeo:consentSubject
    organization_id text REFERENCES organization(id), -- xeo:consentSubject
    consent_purpose text NOT NULL CHECK (consent_purpose IN ('analytics_cookies', 'ad_storage', 'ad_user_data', 'ad_personalization', 'model_training', 'ai_data_use', 'email_marketing', 'other')), -- xeo:consentPurpose
    consent_status text NOT NULL CHECK (consent_status IN ('granted', 'denied', 'unspecified')), -- xeo:consentStatus
    consent_source text CHECK (consent_source IN ('banner', 'form', 'contract', 'api', 'inferred_default')), -- xeo:consentSource
    consent_recorded_at timestamptz NOT NULL, -- xeo:consentRecordedAt
    CHECK ((person_id IS NOT NULL) <> (organization_id IS NOT NULL))
);
