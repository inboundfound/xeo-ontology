// Draft CRM and GTM party layer. All fixture values are fictional.
// Parameters: $hubspot, $apollo, $smartlead, each the corresponding fixture JSON.
// .example is reserved by RFC 2606. Domain reduction here lower-cases, strips
// scheme, path, port and www. A real loader uses the public suffix list and a
// maintained free-mail domain list. The four-part pointers are scoped by tenant.
// Profile paths are lower-cased here for these LinkedIn fixtures. Preserve path
// case for a network whose profile paths are case-sensitive.
// Load in CRM, enrichment, sending-tool order. Neutral basics use first writer
// wins. Titles use the latest referring record's enrichedAt; verification uses
// emailVerifiedAt. Full field provenance is sketched in tables.sql.
// Match confidence belongs to our resolver. Apollo match_confidence is not used.
// receivedAt in the fixtures is the time the loader received a payload: Apollo
// responses and Smartlead webhooks carry no receipt time of their own.

// 1. HubSpot companies resolve by primary domain.
UNWIND $hubspot.companies AS row
MERGE (rec:HUBSPOT_Company {sourceRecordRef: 'hubspot:' + $hubspot.portalId + ':organization:' + row.id})
SET rec.sourceSystem = 'hubspot', rec.name = row.properties.name
WITH *, split(split(toLower(trim(row.properties.linkedin_company_page)), '?')[0], '#')[0] AS profileClean
WITH *, CASE WHEN profileClean ENDS WITH '/' THEN substring(profileClean, 0, size(profileClean)-1) ELSE profileClean END AS profileTrimmed
WITH *, CASE WHEN profileTrimmed IS NULL OR profileTrimmed = '' THEN null
             WHEN profileTrimmed CONTAINS '://' THEN 'https://' + split(profileTrimmed, '://')[1]
             ELSE 'https://' + profileTrimmed END AS profile
SET rec.profileUrl = profile
WITH *, toLower(trim(row.properties.domain)) AS domainRaw
WITH *, CASE WHEN domainRaw CONTAINS '://' THEN split(domainRaw, '://')[1] ELSE domainRaw END AS domainHost
WITH *, split(split(split(split(domainHost, '/')[0], ':')[0], '?')[0], '#')[0] AS domainPortless
WITH *, CASE WHEN domainPortless STARTS WITH 'www.' THEN substring(domainPortless, 4) ELSE domainPortless END AS domain
WITH * WHERE domain IS NOT NULL AND domain <> '' AND NOT domain IN ['gmail.com', 'yahoo.com', 'outlook.com', 'hotmail.com']
MERGE (d:Domain {name: domain})
WITH *
// A record keeps the Organization it already refers to, even if its domain changed.
OPTIONAL MATCH (rec)-[:REFERS_TO]->(resolvedBefore:Organization)
OPTIONAL MATCH (existing:Organization)-[:PRIMARY_DOMAIN]->(d)
WITH *, CASE WHEN existing IS NULL THEN 'created-from-record' ELSE 'domain-match' END AS resolutionMethod
MERGE (org:Organization {id: coalesce(resolvedBefore.id, existing.id, 'org:' + domain)})
// One primary domain per Organization: a later record's other domain is not added.
WITH *
OPTIONAL MATCH (org)-[:PRIMARY_DOMAIN]->(currentDomain:Domain)
FOREACH (_ IN CASE WHEN currentDomain IS NULL THEN [1] ELSE [] END | MERGE (org)-[:PRIMARY_DOMAIN]->(d))
SET org.name = coalesce(org.name, rec.name), org.profileUrl = coalesce(org.profileUrl, rec.profileUrl)
MERGE (rec)-[resolution:REFERS_TO]->(org)
SET resolution.method = coalesce(resolution.method, resolutionMethod)
;

// 2. HubSpot contacts resolve by profile, then email, else a new party.
UNWIND $hubspot.contacts AS row
MERGE (rec:HUBSPOT_Contact {sourceRecordRef: 'hubspot:' + $hubspot.portalId + ':person:' + row.id})
SET rec.sourceSystem = 'hubspot',
    rec.givenName = CASE WHEN trim(coalesce(row.properties.firstname, '')) = '' THEN null ELSE trim(row.properties.firstname) END,
    rec.familyName = CASE WHEN trim(coalesce(row.properties.lastname, '')) = '' THEN null ELSE trim(row.properties.lastname) END,
    rec.personName = CASE WHEN trim(coalesce(row.properties.firstname, '') + ' ' + coalesce(row.properties.lastname, '')) = '' THEN null
        ELSE trim(coalesce(row.properties.firstname, '') + ' ' + coalesce(row.properties.lastname, '')) END,
    rec.emailAddress = CASE WHEN trim(coalesce(row.properties.email, '')) = '' THEN null ELSE toLower(trim(row.properties.email)) END, rec.jobTitle = row.properties.jobtitle,
    rec.emailVerificationStatus = CASE WHEN row.properties.hs_email_bad_address = 'true' THEN 'invalid' ELSE null END
WITH *, split(split(toLower(trim(row.properties.hs_linkedin_url)), '?')[0], '#')[0] AS profileClean
WITH *, CASE WHEN profileClean ENDS WITH '/' THEN substring(profileClean, 0, size(profileClean)-1) ELSE profileClean END AS profileTrimmed
WITH *, CASE WHEN profileTrimmed IS NULL OR profileTrimmed = '' THEN null
             WHEN profileTrimmed CONTAINS '://' THEN 'https://' + split(profileTrimmed, '://')[1]
             ELSE 'https://' + profileTrimmed END AS profile
SET rec.profileUrl = profile
// Resolution runs once per record inside CALL, so a record sees the parties the
// records before it in the same batch created (two rows with one address make
// one Person). A record with neither a profile nor an address is kept, unresolved.
WITH rec
CALL {
  WITH rec
  WITH rec WHERE rec.profileUrl IS NOT NULL OR rec.emailAddress IS NOT NULL
  // Match through the records already resolved, so a Person with several
  // addresses or profiles is found by any of them. A replayed record keeps its party.
  OPTIONAL MATCH (rec)-[:REFERS_TO]->(resolvedBefore:Person)
  OPTIONAL MATCH (profileRecord)-[:REFERS_TO]->(profileParty:Person)
    WHERE rec.profileUrl IS NOT NULL AND profileRecord <> rec AND profileRecord.profileUrl = rec.profileUrl
  OPTIONAL MATCH (emailRecord)-[:REFERS_TO]->(emailParty:Person)
    WHERE rec.emailAddress IS NOT NULL AND emailRecord <> rec AND emailRecord.emailAddress = rec.emailAddress
  // A record's address or profile can change after it resolved; the Person keeps
  // the value it chose, so it is matched directly as well.
  OPTIONAL MATCH (profilePerson:Person) WHERE rec.profileUrl IS NOT NULL AND profilePerson.profileUrl = rec.profileUrl
  OPTIONAL MATCH (emailPerson:Person) WHERE rec.emailAddress IS NOT NULL AND emailPerson.emailAddress = rec.emailAddress
  WITH rec, head(collect(resolvedBefore)) AS already,
       coalesce(head(collect(profileParty)), head(collect(profilePerson))) AS byProfile,
       coalesce(head(collect(emailParty)), head(collect(emailPerson))) AS byEmail
  WITH rec, coalesce(already, byProfile, byEmail) AS found,
       CASE WHEN byProfile IS NOT NULL THEN 'profile-url-match'
            WHEN byEmail IS NOT NULL THEN 'email-match' ELSE 'created-from-record' END AS resolutionMethod
  // The Person's id is minted, never an address or a profile URL (core: Person).
  MERGE (person:Person {id: coalesce(found.id, randomUUID())})
  WITH rec, person, resolutionMethod
  // The latest title time among the party's other records (this record's own
  // earlier value is not a competitor). A replayed older payload still wins for
  // its own record: keeping every revision is the Postgres sketch's field_choice.
  OPTIONAL MATCH (prior)-[:REFERS_TO]->(person) WHERE prior <> rec
  WITH rec, person, resolutionMethod,
       max(CASE WHEN prior.jobTitle IS NOT NULL THEN prior.enrichedAt ELSE null END) AS latestTitleTime
  SET person.givenName = coalesce(person.givenName, rec.givenName),
      person.familyName = coalesce(person.familyName, rec.familyName),
      person.personName = coalesce(person.personName, rec.personName),
      person.emailAddress = coalesce(person.emailAddress, rec.emailAddress),
      person.profileUrl = coalesce(person.profileUrl, rec.profileUrl),
      person.jobTitle = CASE WHEN rec.jobTitle IS NOT NULL AND
          (person.jobTitle IS NULL OR (rec.enrichedAt IS NOT NULL AND
           (latestTitleTime IS NULL OR rec.enrichedAt >= latestTitleTime)))
          THEN rec.jobTitle ELSE person.jobTitle END
  // A verification describes one address: it is taken only for the address the
  // Person carries, never carried over to a different one.
  WITH rec, person, resolutionMethod,
       rec.emailVerificationStatus IS NOT NULL AND rec.emailAddress = person.emailAddress AND
       (person.emailVerificationStatus IS NULL OR (rec.emailVerifiedAt IS NOT NULL AND
        (person.emailVerifiedAt IS NULL OR rec.emailVerifiedAt >= person.emailVerifiedAt))) AS takeVerification
  SET person.emailVerificationStatus = CASE WHEN takeVerification THEN rec.emailVerificationStatus ELSE person.emailVerificationStatus END,
      person.emailVerifiedAt = CASE WHEN takeVerification THEN rec.emailVerifiedAt ELSE person.emailVerifiedAt END
  MERGE (rec)-[resolution:REFERS_TO]->(person)
  SET resolution.method = coalesce(resolution.method, resolutionMethod)
  WITH resolution
  SET resolution.confidence = CASE WHEN resolution.method IN ['profile-url-match', 'email-match']
          THEN 1.0 ELSE resolution.confidence END
}
;

// The associated company record wins over the contact's free-text company.
UNWIND $hubspot.contacts AS row
UNWIND row.associations AS association
MATCH (rec:HUBSPOT_Contact {sourceRecordRef: 'hubspot:' + $hubspot.portalId + ':person:' + row.id})-[:REFERS_TO]->(person:Person)
MATCH (company:HUBSPOT_Company {sourceRecordRef: 'hubspot:' + $hubspot.portalId + ':organization:' + association.companyId})-[:REFERS_TO]->(org:Organization)
MERGE (person)-[:MEMBER_OF]->(org);

// 3. Apollo organizations resolve by primary_domain, falling back to website_url.
UNWIND $apollo.responses AS response
WITH response.person.organization AS row
// A person with no organization (null in the response) has no company record.
WITH row WHERE row IS NOT NULL AND row.id IS NOT NULL
MERGE (rec:APOLLO_Organization {sourceRecordRef: 'apollo:' + $apollo.account + ':organization:' + row.id})
SET rec.sourceSystem = 'apollo', rec.name = row.name, rec.enrichedAt = datetime($apollo.receivedAt)
WITH *, split(split(toLower(trim(row.linkedin_url)), '?')[0], '#')[0] AS profileClean
WITH *, CASE WHEN profileClean ENDS WITH '/' THEN substring(profileClean, 0, size(profileClean)-1) ELSE profileClean END AS profileTrimmed
WITH *, CASE WHEN profileTrimmed IS NULL OR profileTrimmed = '' THEN null
             WHEN profileTrimmed CONTAINS '://' THEN 'https://' + split(profileTrimmed, '://')[1]
             ELSE 'https://' + profileTrimmed END AS profile
SET rec.profileUrl = profile
WITH *, toLower(trim(coalesce(row.primary_domain, row.website_url))) AS domainRaw
WITH *, CASE WHEN domainRaw CONTAINS '://' THEN split(domainRaw, '://')[1] ELSE domainRaw END AS domainHost
WITH *, split(split(split(split(domainHost, '/')[0], ':')[0], '?')[0], '#')[0] AS domainPortless
WITH *, CASE WHEN domainPortless STARTS WITH 'www.' THEN substring(domainPortless, 4) ELSE domainPortless END AS domain
WITH * WHERE domain IS NOT NULL AND domain <> '' AND NOT domain IN ['gmail.com', 'yahoo.com', 'outlook.com', 'hotmail.com']
MERGE (d:Domain {name: domain})
WITH *
// A record keeps the Organization it already refers to, even if its domain changed.
OPTIONAL MATCH (rec)-[:REFERS_TO]->(resolvedBefore:Organization)
OPTIONAL MATCH (existing:Organization)-[:PRIMARY_DOMAIN]->(d)
WITH *, CASE WHEN existing IS NULL THEN 'created-from-record' ELSE 'domain-match' END AS resolutionMethod
MERGE (org:Organization {id: coalesce(resolvedBefore.id, existing.id, 'org:' + domain)})
// One primary domain per Organization: a later record's other domain is not added.
WITH *
OPTIONAL MATCH (org)-[:PRIMARY_DOMAIN]->(currentDomain:Domain)
FOREACH (_ IN CASE WHEN currentDomain IS NULL THEN [1] ELSE [] END | MERGE (org)-[:PRIMARY_DOMAIN]->(d))
SET org.name = coalesce(org.name, rec.name), org.profileUrl = coalesce(org.profileUrl, rec.profileUrl)
MERGE (rec)-[resolution:REFERS_TO]->(org)
SET resolution.method = coalesce(resolution.method, resolutionMethod)
;

// Apollo people. The placeholder is discarded before any identity matching.
UNWIND $apollo.responses AS response
WITH response.person AS row
// An unmatched enrichment returns person: null; it has no record to keep.
WITH row WHERE row IS NOT NULL AND row.id IS NOT NULL
MERGE (rec:APOLLO_Person {sourceRecordRef: 'apollo:' + $apollo.account + ':person:' + row.id})
SET rec.sourceSystem = 'apollo',
    rec.givenName = CASE WHEN trim(coalesce(row.first_name, '')) = '' THEN null ELSE trim(row.first_name) END,
    rec.familyName = CASE WHEN trim(coalesce(row.last_name, '')) = '' THEN null ELSE trim(row.last_name) END,
    rec.personName = CASE WHEN trim(coalesce(row.name, '')) = '' THEN null ELSE trim(row.name) END, rec.jobTitle = row.title,
    rec.emailAddress = CASE WHEN trim(coalesce(row.email, '')) = ''
        OR toLower(trim(row.email)) = 'email_not_unlocked@domain.com'
        THEN null ELSE toLower(trim(row.email)) END,
    rec.enrichedAt = datetime($apollo.receivedAt)
// email_status describes the address Apollo holds, and reads verified even behind
// the placeholder. With no address revealed (placeholder, blank or missing) it
// describes nothing we hold: drop it.
WITH *, rec.emailAddress IS NULL AS hidden
SET rec.emailVerifiedAt = CASE WHEN hidden THEN null ELSE datetime($apollo.receivedAt) END,
    rec.emailVerificationStatus = CASE WHEN hidden THEN null ELSE CASE row.email_status WHEN 'verified' THEN 'verified'
        WHEN 'extrapolated' THEN 'unverified' WHEN 'unavailable' THEN 'unavailable' ELSE null END END
WITH *, split(split(toLower(trim(row.linkedin_url)), '?')[0], '#')[0] AS profileClean
WITH *, CASE WHEN profileClean ENDS WITH '/' THEN substring(profileClean, 0, size(profileClean)-1) ELSE profileClean END AS profileTrimmed
WITH *, CASE WHEN profileTrimmed IS NULL OR profileTrimmed = '' THEN null
             WHEN profileTrimmed CONTAINS '://' THEN 'https://' + split(profileTrimmed, '://')[1]
             ELSE 'https://' + profileTrimmed END AS profile
SET rec.profileUrl = profile
// Resolution runs once per record inside CALL, so a record sees the parties the
// records before it in the same batch created (two rows with one address make
// one Person). A record with neither a profile nor an address is kept, unresolved.
WITH rec
CALL {
  WITH rec
  WITH rec WHERE rec.profileUrl IS NOT NULL OR rec.emailAddress IS NOT NULL
  // Match through the records already resolved, so a Person with several
  // addresses or profiles is found by any of them. A replayed record keeps its party.
  OPTIONAL MATCH (rec)-[:REFERS_TO]->(resolvedBefore:Person)
  OPTIONAL MATCH (profileRecord)-[:REFERS_TO]->(profileParty:Person)
    WHERE rec.profileUrl IS NOT NULL AND profileRecord <> rec AND profileRecord.profileUrl = rec.profileUrl
  OPTIONAL MATCH (emailRecord)-[:REFERS_TO]->(emailParty:Person)
    WHERE rec.emailAddress IS NOT NULL AND emailRecord <> rec AND emailRecord.emailAddress = rec.emailAddress
  // A record's address or profile can change after it resolved; the Person keeps
  // the value it chose, so it is matched directly as well.
  OPTIONAL MATCH (profilePerson:Person) WHERE rec.profileUrl IS NOT NULL AND profilePerson.profileUrl = rec.profileUrl
  OPTIONAL MATCH (emailPerson:Person) WHERE rec.emailAddress IS NOT NULL AND emailPerson.emailAddress = rec.emailAddress
  WITH rec, head(collect(resolvedBefore)) AS already,
       coalesce(head(collect(profileParty)), head(collect(profilePerson))) AS byProfile,
       coalesce(head(collect(emailParty)), head(collect(emailPerson))) AS byEmail
  WITH rec, coalesce(already, byProfile, byEmail) AS found,
       CASE WHEN byProfile IS NOT NULL THEN 'profile-url-match'
            WHEN byEmail IS NOT NULL THEN 'email-match' ELSE 'created-from-record' END AS resolutionMethod
  // The Person's id is minted, never an address or a profile URL (core: Person).
  MERGE (person:Person {id: coalesce(found.id, randomUUID())})
  WITH rec, person, resolutionMethod
  // The latest title time among the party's other records (this record's own
  // earlier value is not a competitor). A replayed older payload still wins for
  // its own record: keeping every revision is the Postgres sketch's field_choice.
  OPTIONAL MATCH (prior)-[:REFERS_TO]->(person) WHERE prior <> rec
  WITH rec, person, resolutionMethod,
       max(CASE WHEN prior.jobTitle IS NOT NULL THEN prior.enrichedAt ELSE null END) AS latestTitleTime
  SET person.givenName = coalesce(person.givenName, rec.givenName),
      person.familyName = coalesce(person.familyName, rec.familyName),
      person.personName = coalesce(person.personName, rec.personName),
      person.emailAddress = coalesce(person.emailAddress, rec.emailAddress),
      person.profileUrl = coalesce(person.profileUrl, rec.profileUrl),
      person.jobTitle = CASE WHEN rec.jobTitle IS NOT NULL AND
          (person.jobTitle IS NULL OR (rec.enrichedAt IS NOT NULL AND
           (latestTitleTime IS NULL OR rec.enrichedAt >= latestTitleTime)))
          THEN rec.jobTitle ELSE person.jobTitle END
  // A verification describes one address: it is taken only for the address the
  // Person carries, never carried over to a different one.
  WITH rec, person, resolutionMethod,
       rec.emailVerificationStatus IS NOT NULL AND rec.emailAddress = person.emailAddress AND
       (person.emailVerificationStatus IS NULL OR (rec.emailVerifiedAt IS NOT NULL AND
        (person.emailVerifiedAt IS NULL OR rec.emailVerifiedAt >= person.emailVerifiedAt))) AS takeVerification
  SET person.emailVerificationStatus = CASE WHEN takeVerification THEN rec.emailVerificationStatus ELSE person.emailVerificationStatus END,
      person.emailVerifiedAt = CASE WHEN takeVerification THEN rec.emailVerifiedAt ELSE person.emailVerifiedAt END
  MERGE (rec)-[resolution:REFERS_TO]->(person)
  SET resolution.method = coalesce(resolution.method, resolutionMethod)
  WITH resolution
  SET resolution.confidence = CASE WHEN resolution.method IN ['profile-url-match', 'email-match']
          THEN 1.0 ELSE resolution.confidence END
}
;

// Apollo's company is the person's current membership when supplied.
UNWIND $apollo.responses AS response
MATCH (rec:APOLLO_Person {sourceRecordRef: 'apollo:' + $apollo.account + ':person:' + response.person.id})-[:REFERS_TO]->(person:Person)
MATCH (company:APOLLO_Organization {sourceRecordRef: 'apollo:' + $apollo.account + ':organization:' + response.person.organization.id})-[:REFERS_TO]->(org:Organization)
MERGE (person)-[:MEMBER_OF]->(org);

// 4. Smartlead leads resolve by profile, then email. Ben joins Apollo by profile.
UNWIND $smartlead.leads AS row
MERGE (rec:SMARTLEAD_Lead {sourceRecordRef: 'smartlead:' + $smartlead.account + ':person:' + toString(row.id)})
SET rec.sourceSystem = 'smartlead',
    rec.givenName = CASE WHEN trim(coalesce(row.first_name, '')) = '' THEN null ELSE trim(row.first_name) END,
    rec.familyName = CASE WHEN trim(coalesce(row.last_name, '')) = '' THEN null ELSE trim(row.last_name) END,
    rec.personName = CASE WHEN trim(coalesce(row.first_name, '') + ' ' + coalesce(row.last_name, '')) = '' THEN null
        ELSE trim(coalesce(row.first_name, '') + ' ' + coalesce(row.last_name, '')) END,
    rec.emailAddress = CASE WHEN trim(coalesce(row.email, '')) = '' THEN null ELSE toLower(trim(row.email)) END,
    rec.jobTitle = row.custom_fields.job_title
WITH *, split(split(toLower(trim(row.linkedin_profile)), '?')[0], '#')[0] AS profileClean
WITH *, CASE WHEN profileClean ENDS WITH '/' THEN substring(profileClean, 0, size(profileClean)-1) ELSE profileClean END AS profileTrimmed
WITH *, CASE WHEN profileTrimmed IS NULL OR profileTrimmed = '' THEN null
             WHEN profileTrimmed CONTAINS '://' THEN 'https://' + split(profileTrimmed, '://')[1]
             ELSE 'https://' + profileTrimmed END AS profile
SET rec.profileUrl = profile
// Resolution runs once per record inside CALL, so a record sees the parties the
// records before it in the same batch created (two rows with one address make
// one Person). A record with neither a profile nor an address is kept, unresolved.
WITH rec
CALL {
  WITH rec
  WITH rec WHERE rec.profileUrl IS NOT NULL OR rec.emailAddress IS NOT NULL
  // Match through the records already resolved, so a Person with several
  // addresses or profiles is found by any of them. A replayed record keeps its party.
  OPTIONAL MATCH (rec)-[:REFERS_TO]->(resolvedBefore:Person)
  OPTIONAL MATCH (profileRecord)-[:REFERS_TO]->(profileParty:Person)
    WHERE rec.profileUrl IS NOT NULL AND profileRecord <> rec AND profileRecord.profileUrl = rec.profileUrl
  OPTIONAL MATCH (emailRecord)-[:REFERS_TO]->(emailParty:Person)
    WHERE rec.emailAddress IS NOT NULL AND emailRecord <> rec AND emailRecord.emailAddress = rec.emailAddress
  // A record's address or profile can change after it resolved; the Person keeps
  // the value it chose, so it is matched directly as well.
  OPTIONAL MATCH (profilePerson:Person) WHERE rec.profileUrl IS NOT NULL AND profilePerson.profileUrl = rec.profileUrl
  OPTIONAL MATCH (emailPerson:Person) WHERE rec.emailAddress IS NOT NULL AND emailPerson.emailAddress = rec.emailAddress
  WITH rec, head(collect(resolvedBefore)) AS already,
       coalesce(head(collect(profileParty)), head(collect(profilePerson))) AS byProfile,
       coalesce(head(collect(emailParty)), head(collect(emailPerson))) AS byEmail
  WITH rec, coalesce(already, byProfile, byEmail) AS found,
       CASE WHEN byProfile IS NOT NULL THEN 'profile-url-match'
            WHEN byEmail IS NOT NULL THEN 'email-match' ELSE 'created-from-record' END AS resolutionMethod
  // The Person's id is minted, never an address or a profile URL (core: Person).
  MERGE (person:Person {id: coalesce(found.id, randomUUID())})
  WITH rec, person, resolutionMethod
  // The latest title time among the party's other records (this record's own
  // earlier value is not a competitor). A replayed older payload still wins for
  // its own record: keeping every revision is the Postgres sketch's field_choice.
  OPTIONAL MATCH (prior)-[:REFERS_TO]->(person) WHERE prior <> rec
  WITH rec, person, resolutionMethod,
       max(CASE WHEN prior.jobTitle IS NOT NULL THEN prior.enrichedAt ELSE null END) AS latestTitleTime
  SET person.givenName = coalesce(person.givenName, rec.givenName),
      person.familyName = coalesce(person.familyName, rec.familyName),
      person.personName = coalesce(person.personName, rec.personName),
      person.emailAddress = coalesce(person.emailAddress, rec.emailAddress),
      person.profileUrl = coalesce(person.profileUrl, rec.profileUrl),
      person.jobTitle = CASE WHEN rec.jobTitle IS NOT NULL AND
          (person.jobTitle IS NULL OR (rec.enrichedAt IS NOT NULL AND
           (latestTitleTime IS NULL OR rec.enrichedAt >= latestTitleTime)))
          THEN rec.jobTitle ELSE person.jobTitle END
  // A verification describes one address: it is taken only for the address the
  // Person carries, never carried over to a different one.
  WITH rec, person, resolutionMethod,
       rec.emailVerificationStatus IS NOT NULL AND rec.emailAddress = person.emailAddress AND
       (person.emailVerificationStatus IS NULL OR (rec.emailVerifiedAt IS NOT NULL AND
        (person.emailVerifiedAt IS NULL OR rec.emailVerifiedAt >= person.emailVerifiedAt))) AS takeVerification
  SET person.emailVerificationStatus = CASE WHEN takeVerification THEN rec.emailVerificationStatus ELSE person.emailVerificationStatus END,
      person.emailVerifiedAt = CASE WHEN takeVerification THEN rec.emailVerifiedAt ELSE person.emailVerifiedAt END
  MERGE (rec)-[resolution:REFERS_TO]->(person)
  SET resolution.method = coalesce(resolution.method, resolutionMethod)
  WITH resolution
  SET resolution.confidence = CASE WHEN resolution.method IN ['profile-url-match', 'email-match']
          THEN 1.0 ELSE resolution.confidence END
}
;

// A lead's company URL resolves an Organization, without inventing a company record.
UNWIND $smartlead.leads AS row
MATCH (rec:SMARTLEAD_Lead {sourceRecordRef: 'smartlead:' + $smartlead.account + ':person:' + toString(row.id)})-[:REFERS_TO]->(person:Person)
WITH *, toLower(trim(coalesce(row.company_url, row.website))) AS domainRaw
WITH *, CASE WHEN domainRaw CONTAINS '://' THEN split(domainRaw, '://')[1] ELSE domainRaw END AS domainHost
WITH *, split(split(split(split(domainHost, '/')[0], ':')[0], '?')[0], '#')[0] AS domainPortless
WITH *, CASE WHEN domainPortless STARTS WITH 'www.' THEN substring(domainPortless, 4) ELSE domainPortless END AS domain
WITH * WHERE domain IS NOT NULL AND domain <> '' AND NOT domain IN ['gmail.com', 'yahoo.com', 'outlook.com', 'hotmail.com']
MERGE (d:Domain {name: domain})
WITH *
OPTIONAL MATCH (existing:Organization)-[:PRIMARY_DOMAIN]->(d)
MERGE (org:Organization {id: coalesce(existing.id, 'org:' + domain)})
SET org.name = coalesce(org.name, row.company_name)
// One primary domain per Organization: a later record's other domain is not added.
WITH *
OPTIONAL MATCH (org)-[:PRIMARY_DOMAIN]->(currentDomain:Domain)
FOREACH (_ IN CASE WHEN currentDomain IS NULL THEN [1] ELSE [] END | MERGE (org)-[:PRIMARY_DOMAIN]->(d))
MERGE (person)-[:MEMBER_OF]->(org);

// 5. Each history message is a neutral Touchpoint, keyed by its source record.
UNWIND $smartlead.leads AS row
MATCH (rec:SMARTLEAD_Lead {sourceRecordRef: 'smartlead:' + $smartlead.account + ':person:' + toString(row.id)})-[:REFERS_TO]->(person:Person)
UNWIND $smartlead.history[toString(row.id)] AS message
WITH * WHERE message.type IN ['SENT', 'REPLY']
WITH *, 'smartlead:' + $smartlead.account + ':message:' + message.message_id AS ref
MERGE (touch:Touchpoint {id: ref})
SET touch.sourceRecordRef = ref, touch.sourceSystem = 'smartlead',
    touch.touchType = CASE message.type WHEN 'SENT' THEN 'email' ELSE 'email_reply' END,
    touch.touchDirection = CASE message.type WHEN 'SENT' THEN 'outbound' ELSE 'inbound' END,
    touch.occurredAt = datetime(message.time),
    touch.outreachSequenceRef = 'smartlead:' + $smartlead.account + ':campaign:' + toString($smartlead.campaign_id),
    touch.outreachStep = toInteger(message.email_seq_number)
MERGE (touch)-[:TOUCH_OF]->(person);

// 6. A category event judges the latest inbound touch for this lead, in the
// event's campaign, received no later than the event itself.
UNWIND $smartlead.events AS event
WITH event WHERE event.event_type = 'LEAD_CATEGORY_UPDATED'
MATCH (rec:SMARTLEAD_Lead {sourceRecordRef: 'smartlead:' + $smartlead.account + ':person:' + toString(event.lead_id)})-[:REFERS_TO]->(person:Person)
MATCH (touch:Touchpoint {touchDirection: 'inbound', outreachSequenceRef: 'smartlead:' + $smartlead.account + ':campaign:' + toString(coalesce(event.campaign_id, $smartlead.campaign_id))})-[:TOUCH_OF]->(person)
WHERE touch.sourceRecordRef IN [message IN $smartlead.history[toString(event.lead_id)] |
    'smartlead:' + $smartlead.account + ':message:' + message.message_id]
  AND (event.receivedAt IS NULL OR touch.occurredAt <= datetime(event.receivedAt))
WITH event, touch ORDER BY touch.occurredAt DESC, touch.id DESC
WITH event, head(collect(touch)) AS latest
SET latest.replyCategory = CASE coalesce(event.lead_data.category.name, event.category)
    WHEN 'Meeting Request' THEN 'meeting_request' WHEN 'Interested' THEN 'interested'
    WHEN 'Not Interested' THEN 'not_interested' WHEN 'Do Not Contact' THEN 'do_not_contact'
    WHEN 'Information Request' THEN 'information_request' ELSE 'other' END;

// 7. Unsubscription appends a Consent. Replay matches this event, never an earlier choice.
UNWIND $smartlead.events AS event
WITH event WHERE event.event_type = 'LEAD_UNSUBSCRIBED'
// The documented payload names the lead by email only (lead_email), not by id.
MATCH (rec:SMARTLEAD_Lead {sourceSystem: 'smartlead', emailAddress: toLower(trim(event.lead_email))})-[:REFERS_TO]->(person:Person)
WHERE rec.sourceRecordRef STARTS WITH 'smartlead:' + $smartlead.account + ':'
MERGE (consent:Consent {id: 'smartlead:' + $smartlead.account + ':consent:' + split(rec.sourceRecordRef, ':')[3] + ':' + event.receivedAt})
ON CREATE SET consent.consentPurpose = 'email_marketing', consent.consentStatus = 'denied',
    consent.consentSource = 'api', consent.consentRecordedAt = datetime(event.receivedAt)
MERGE (consent)-[:CONSENT_SUBJECT]->(person);
