#!/usr/bin/env python3
"""Run the fictional GTM loader twice in one embedded database session.

Run: uv run --offline --no-project --python 3.12 --with rdflib --with pyshacl python tools/test_gtm_loader.py

Neo4j 5 by hand: open cypher-shell, then bind :param hubspot => <hubspot JSON>,
:param apollo => <apollo JSON>, :param smartlead => <smartlead JSON> using the
fixture files' contents. Paste examples/gtm/load.cypher, then the queries below.
Paste it again to check replay counts. No APOC or database extension is needed.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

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


def main() -> int:
    relate = shutil.which('relate')
    if relate is None:
        print('skipped: relate not installed')
        return 0
    try:
        run(relate, 'examples/gtm/fixtures', CHECKS)
        run(relate, 'examples/gtm/fixtures/edge', EDGE_CHECKS)
    except (ValueError, AssertionError) as exc:
        print(f'FAILED: {exc}', file=sys.stderr)
        return 1
    print('PASSED: 2 people, 2 organizations, 4 touchpoints, 1 consent; edge cases hold; replay is idempotent')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
