#!/usr/bin/env python3
"""Run the fictional GTM loader twice in one embedded database session.

Run: uv run --offline --no-project --python 3.12 --with rdflib --with pyshacl python tools/test_gtm_loader.py

Neo4j 5 by hand: open cypher-shell, then bind :param hubspot => <hubspot JSON>,
:param apollo => <apollo JSON>, :param smartlead => <smartlead JSON> using the
fixture files' contents. Paste examples/gtm/load.cypher, then the queries below.
Paste it again to check replay counts. No APOC or database extension is needed.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent.parent

# Each assertion is returned by a query in the same session as the writes.
CHECKS = [
    ('people', 'MATCH (p:Person) RETURN count(p) AS n', [{'n': 2}]),
    ('party records', '''MATCH (r)-[e:REFERS_TO]->(p:Person)
        RETURN p.personName AS name, count(r) AS n ORDER BY name''',
     [{'name': 'Ana Reyes', 'n': 3}, {'name': 'Ben Okafor', 'n': 2}]),
    ('profile resolution', '''MATCH (a:APOLLO_Person)-[:REFERS_TO]->(p:Person)<-[r:REFERS_TO]-(s:SMARTLEAD_Lead)
        WHERE p.personName = 'Ben Okafor'
        RETURN a.emailAddress AS hidden, s.emailAddress AS email, r.method AS method, r.confidence AS confidence''',
     [{'hidden': None, 'email': 'ben.okafor@bluepeak.example', 'method': 'profile-url-match', 'confidence': 1.0}]),
    ('hidden address has no status', '''MATCH (a:APOLLO_Person)-[:REFERS_TO]->(p:Person {personName: 'Ben Okafor'})
        RETURN a.emailVerificationStatus AS apolloStatus, p.emailVerificationStatus AS status''',
     [{'apolloStatus': None, 'status': None}]),
    ('placeholder removed', "MATCH (n) WHERE n.emailAddress = 'email_not_unlocked@domain.com' RETURN count(n) AS n", [{'n': 0}]),
    ('Ana chosen values', '''MATCH (p:Person {personName: 'Ana Reyes'})
        RETURN p.emailAddress AS email, p.jobTitle AS title, p.profileUrl AS profile,
               p.emailVerificationStatus AS status''',
     [{'email': 'ana.reyes@northwindfab.example', 'title': 'VP Finance',
       'profile': 'https://www.linkedin.com/in/ana-reyes-example', 'status': 'verified'}]),
    ('person ids are minted', '''MATCH (p:Person)
        WHERE p.id CONTAINS '@' OR p.id CONTAINS 'linkedin' OR p.id CONTAINS 'http'
        RETURN count(p) AS n''', [{'n': 0}]),
    ('Ana resolution methods', '''MATCH (r)-[e:REFERS_TO]->(p:Person {personName: 'Ana Reyes'})
        RETURN r.sourceSystem AS system, e.method AS method ORDER BY system''',
     [{'system': 'apollo', 'method': 'profile-url-match'},
      {'system': 'hubspot', 'method': 'created-from-record'},
      {'system': 'smartlead', 'method': 'profile-url-match'}]),
    ('organizations', 'MATCH (o:Organization) RETURN count(o) AS n', [{'n': 2}]),
    ('primary domains', '''MATCH (o:Organization)-[:PRIMARY_DOMAIN]->(d:Domain)
        RETURN o.name AS name, d.name AS domain ORDER BY name''',
     [{'name': 'Bluepeak Tooling', 'domain': 'bluepeak.example'},
      {'name': 'Northwind Fabrication', 'domain': 'northwindfab.example'}]),
    ('memberships', '''MATCH (p:Person)-[:MEMBER_OF]->(o:Organization)
        RETURN p.personName AS person, o.name AS organization ORDER BY person''',
     [{'person': 'Ana Reyes', 'organization': 'Northwind Fabrication'},
      {'person': 'Ben Okafor', 'organization': 'Bluepeak Tooling'}]),
    ('touch count', 'MATCH (t:Touchpoint) RETURN count(t) AS n', [{'n': 4}]),
    ('touch parties', 'MATCH (t:Touchpoint)-[:TOUCH_OF]->(p:Person) RETURN count(t) AS n', [{'n': 4}]),
    ('touch identity', '''MATCH (t:Touchpoint) WHERE t.id <> t.sourceRecordRef OR t.sourceRecordRef IS NULL
        RETURN count(t) AS n''', [{'n': 0}]),
    ('reply', '''MATCH (t:Touchpoint) WHERE t.replyCategory IS NOT NULL
        RETURN t.replyCategory AS category, t.touchDirection AS direction,
               t.outcomeJudgedBy AS judgedBy''',
     [{'category': 'meeting_request', 'direction': 'inbound', 'judgedBy': None}]),
    ('consent count', 'MATCH (c:Consent) RETURN count(c) AS n', [{'n': 1}]),
    ('consent subject', '''MATCH (c:Consent)-[:CONSENT_SUBJECT]->(p:Person)
        RETURN c.consentStatus AS status, c.consentPurpose AS purpose, p.personName AS name''',
     [{'status': 'denied', 'purpose': 'email_marketing', 'name': 'Ben Okafor'}]),
    ('match confidence', '''MATCH (r)-[e:REFERS_TO]->(p:Person)
        WHERE e.method IN ['email-match', 'profile-url-match']
        RETURN count(e) AS n, min(e.confidence) AS lowest''', [{'n': 3, 'lowest': 1.0}]),
    ('all node counts', 'MATCH (n) RETURN count(n) AS n', [{'n': 20}]),
    ('all edge counts', 'MATCH ()-[r]->() RETURN count(r) AS n', [{'n': 18}]),
]


# Edge cases from review: blank addresses are not match keys; two rows with one
# address in a single batch make one Person; a person with no organization loads.
EDGE_CHECKS = [
    ('edge people', 'MATCH (p:Person) RETURN p.personName AS name ORDER BY name',
     [{'name': 'Cara Diaz'}, {'name': 'Dee Park'}]),
    ('edge same address in one batch', '''MATCH (r:SMARTLEAD_Lead)-[:REFERS_TO]->(p:Person)
        RETURN p.personName AS name, count(r) AS n''', [{'name': 'Dee Park', 'n': 2}]),
    ('edge blank addresses unresolved', '''MATCH (r:HUBSPOT_Contact) WHERE NOT (r)-[:REFERS_TO]->()
        RETURN count(r) AS n, count(r.emailAddress) AS withAddress''', [{'n': 2, 'withAddress': 0}]),
    ('edge no organization record', 'MATCH (o:APOLLO_Organization) RETURN count(o) AS n', [{'n': 0}]),
    ('edge one primary domain each', '''MATCH (o:Organization)-[:PRIMARY_DOMAIN]->(d)
        WITH o, count(d) AS n WHERE n > 1 RETURN count(o) AS n''', [{'n': 0}]),
]


def run(relate: str, fixtures: str, checks: list) -> None:
    """Load the fixtures twice in one :memory: session; every check holds after each load."""
    loader = (HERE / 'examples/gtm/load.cypher').read_text()
    assertions = '\n'.join(query + ';' for _, query, _ in checks)
    # --json on multi-statement stdin emits one JSON envelope per statement,
    # including writes with empty data. Mark assertion rows by their position
    # after each full loader, rather than depending on timing/plan fields.
    script = loader + '\n' + assertions + '\n' + loader + '\n' + assertions
    command = [relate, '--json', '--max-rows', '0']
    for name in ('hubspot', 'apollo', 'smartlead'):
        command += ['--fetch-params', f'{name}={fixtures}/{name}.json']
    command += ['query', '--database', ':memory:']
    result = subprocess.run(command, input=script, text=True, capture_output=True, cwd=HERE)
    if result.returncode:
        raise AssertionError(result.stderr or result.stdout)
    envelopes = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    if len(envelopes) % 2:
        raise AssertionError('expected equal result batches for the two loads')
    half = len(envelopes) // 2
    if half < len(checks):
        raise AssertionError('assertion results are missing')
    for iteration, offset in ((1, half - len(checks)), (2, len(envelopes) - len(checks))):
        for (name, _, expected), envelope in zip(checks, envelopes[offset:offset + len(checks)], strict=True):
            actual = envelope.get('data')
            if actual != expected:
                raise AssertionError(f'{fixtures}, load {iteration}, {name}: expected {expected!r}, got {actual!r}')
        print(f'{fixtures}, load {iteration}: {len(checks)} assertions passed')


def empty_batch() -> dict:
    return {'hubspot': {'portalId': '3003', 'companies': [], 'contacts': [], 'emails': []},
            'apollo': {'account': 'acct-3', 'receivedAt': '2026-12-22T12:00:00Z', 'responses': []},
            'smartlead': {'account': 'sl-3', 'campaign_id': 7, 'receivedAt': '2026-12-23T12:00:00Z',
                          'leads': [], 'history': {}, 'events': []}}


def contact(record_id: str, email: str, first: str = '', last: str = '') -> dict:
    return {'id': record_id, 'properties': {'firstname': first, 'lastname': last, 'email': email},
            'associations': []}


def apollo_person(record_id: str, email: str | None, name: str) -> dict:
    first, _, last = name.partition(' ')
    return {'person': {'id': record_id, 'first_name': first, 'last_name': last, 'name': name,
                       'email': email, 'email_status': 'verified', 'linkedin_url': None,
                       'organization': None}}


def sequence_scenarios() -> list:
    """Scenarios from the second review (2026-12-23), each a list of batches loaded in order."""
    scenarios = []
    # A blank CRM name does not block a later source's real name.
    b = empty_batch()
    b['hubspot']['contacts'] = [contact('101', 'eve@echo.example')]
    b['apollo']['responses'] = [apollo_person('a-eve', 'eve@echo.example', 'Eve Ito')]
    scenarios.append(('blank CRM name', [b],
                      'MATCH (p:Person) RETURN p.personName AS name, p.givenName AS given',
                      [{'name': 'Eve Ito', 'given': 'Eve'}]))
    # A CRM record's address changes; a later record with the old address finds the same Person.
    b1, b2, b3 = empty_batch(), empty_batch(), empty_batch()
    b1['hubspot']['contacts'] = [contact('102', 'old@fern.example', 'Fay', 'Ng')]
    b2['hubspot']['contacts'] = [contact('102', 'new@fern.example', 'Fay', 'Ng')]
    b3['apollo']['responses'] = [apollo_person('a-fay', 'old@fern.example', 'Fay Ng')]
    scenarios.append(('address changed after resolution', [b1, b2, b3],
                      'MATCH (p:Person) RETURN count(p) AS n', [{'n': 1}]))
    # An unmatched Apollo response (person: null) loads nothing and does not fail.
    b = empty_batch()
    b['apollo']['responses'] = [{'person': None}]
    scenarios.append(('unmatched Apollo response', [b],
                      'MATCH (n) RETURN count(n) AS n', [{'n': 0}]))
    # A missing Apollo address carries no verification status.
    b = empty_batch()
    b['apollo']['responses'] = [apollo_person('a-gus', None, 'Gus Hale')]
    scenarios.append(('missing Apollo address has no status', [b],
                      'MATCH (r:APOLLO_Person) RETURN r.emailVerificationStatus AS status, r.emailVerifiedAt AS at',
                      [{'status': None, 'at': None}]))
    # A category event never judges a reply received after it, or one in another campaign.
    b = empty_batch()
    b['smartlead']['leads'] = [{'id': 5, 'first_name': 'Hal', 'last_name': 'Ivy', 'email': 'hal@iris.example',
                                'company_name': None, 'company_url': None, 'linkedin_profile': None,
                                'custom_fields': {}}]
    b['smartlead']['history'] = {'5': [
        {'type': 'REPLY', 'time': '2026-12-23T09:00:00Z', 'email_seq_number': '1', 'message_id': 'r1@iris.example'},
        {'type': 'REPLY', 'time': '2026-12-24T09:00:00Z', 'email_seq_number': '2', 'message_id': 'r2@iris.example'}]}
    b['smartlead']['events'] = [
        {'event_type': 'LEAD_CATEGORY_UPDATED', 'lead_id': 5, 'category': 'Interested', 'campaign_id': 7,
         'receivedAt': '2026-12-23T10:00:00Z'},
        {'event_type': 'LEAD_CATEGORY_UPDATED', 'lead_id': 5, 'category': 'Not Interested', 'campaign_id': 999,
         'receivedAt': '2026-12-25T10:00:00Z'}]
    scenarios.append(('category judges a past reply in its campaign', [b],
                      'MATCH (t:Touchpoint) RETURN t.outreachStep AS step, t.replyCategory AS category ORDER BY step',
                      [{'step': 1, 'category': 'interested'}, {'step': 2, 'category': None}]))
    return scenarios


def run_sequences(relate: str) -> None:
    """Load each scenario's batches in order in one :memory: session, then check one query."""
    loader = (HERE / 'examples/gtm/load.cypher').read_text()
    with tempfile.TemporaryDirectory() as tmp:
        for name, batches, query, expected in sequence_scenarios():
            command, script = [relate, '--json', '--max-rows', '0'], ''
            for i, batch in enumerate(batches):
                for source, value in batch.items():
                    path = Path(tmp) / f'{source}{i}.json'
                    path.write_text(json.dumps(copy.deepcopy(value)))
                    command += ['--fetch-params', f'{source}{i}={path}']
                script += re.sub(r'\$(hubspot|apollo|smartlead)\b', lambda m: f'${m[1]}{i}', loader) + '\n'
            command += ['query', '--database', ':memory:']
            result = subprocess.run(command, input=script + query + ';', text=True, capture_output=True, cwd=HERE)
            if result.returncode:
                raise AssertionError(f'{name}: {result.stderr or result.stdout}')
            lines = [line for line in result.stdout.splitlines() if line.strip()]
            actual = json.loads(lines[-1]).get('data')
            if actual != expected:
                raise AssertionError(f'{name}: expected {expected!r}, got {actual!r}')
            print(f'sequence: {name} holds')


def main() -> int:
    relate = shutil.which('relate')
    if relate is None:
        print('skipped: relate not installed')
        return 0
    try:
        run(relate, 'examples/gtm/fixtures', CHECKS)
        run(relate, 'examples/gtm/fixtures/edge', EDGE_CHECKS)
        run_sequences(relate)
    except (ValueError, AssertionError) as exc:
        print(f'FAILED: {exc}', file=sys.stderr)
        return 1
    print('PASSED: 2 people, 2 organizations, 4 touchpoints, 1 consent; edge cases and sequences hold; replay is idempotent')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
