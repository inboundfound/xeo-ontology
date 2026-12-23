#!/usr/bin/env python3
"""Validate the XEO repository against its own rules.

One command, run locally and in CI, that fails when the ontology and the files
projected from it disagree:

  1. PARSE        every xeo-*.ttl module, every mappings/*.ttl file and the
                  SHACL shapes parse as Turtle.
  2. TERMS        every class and property has rdfs:label, dct:description and a
                  valid xeo:xeoLayer, and an observation names its
                  xeo:groundedIn; every annotation property has an
                  rdfs:comment; every xeo: term a declaration points at
                  (domain, range, subPropertyOf, ...) is itself declared; all
                  modules carry the same owl:versionInfo.
  2b. MODULES     core loads alone: it points at no add-on's term with a
                  domain, range, subclass or subproperty link. Links between
                  two add-ons are listed as optional.
  3. SCHEMES      every concept has a notation, label and definition; codes are
                  unique within a scheme; every scheme fills a declared slot.
                  In a vendor scheme (one file per tool in mappings/) every
                  concept instead names the slot it fills, one SKOS match, a
                  scope note, a dated source and a mapping confidence. The
                  mappings are not part of the ontology: no module may point
                  at a mapping concept.
  3b. STATUS      xeo:termStatus is 'core', 'extension' or 'draft'; a draft
                  class is listed with the example that loads it, or as
                  loaded by none (a note, never a failure: lifting the mark is
                  the maintainer's call); a deprecated term
                  or concept names its replacement in rdfs:seeAlso and is
                  still declared (removal comes in a later release, never by
                  deprecation alone);
                  every earlier objectiveMetric code has its Metric in
                  xeos:metric under the same code; every Metric in the
                  reference schemes conforms to the shapes.
  4. CONTEXT      context.jsonld maps every class, property and individual, and
                  maps nothing that is not declared.
  5. GENERATED    neo4j-profile.json, context.neo4j.jsonld, docs/neo4j-profile.md,
                  schemes.json and xeo/index.html are what the generators would
                  write now (regenerated in memory and compared).
  6. EXAMPLES     every examples/*.jsonld uses only declared terms and concepts
                  and conforms to shapes/xeo-shapes.ttl; every
                  examples/invalid/*.jsonld breaks exactly the shapes it says
                  it breaks, so a shape that stops firing is caught too.
  6b. PROFILES    every optional profile in shapes/profiles/*.ttl parses,
                  carries the release's version, constrains only declared
                  terms and declares none; the data in
                  examples/profiles/<name>/ conforms to the base shapes and the
                  profile together, and the data in its invalid/ folder breaks
                  exactly the profile shapes it says it breaks. A profile is
                  optional: the examples in examples/ are never held to one.

  6c. GTM LOADER   example graph names agree with the profile and vendor-label
                  table; SQL columns name declared terms or implementation data.

Exits non-zero on any failure.

Usage:  uv run --no-project --with rdflib --with pyshacl python tools/validate.py
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import sys

from rdflib import Graph, Namespace, RDF, RDFS, OWL, URIRef
from rdflib.namespace import DCTERMS, SKOS

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_docs  # noqa: E402
import gen_profile  # noqa: E402
import gen_schemes  # noqa: E402

# examples/invalid/ carries ill-typed literals on purpose; rdflib logs a traceback
# for each one it cannot convert, which reads like a crash in a passing run.
logging.getLogger("rdflib.term").setLevel(logging.CRITICAL)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
XEO = Namespace("https://xeoontology.org/xeo#")
XEOS = Namespace("https://xeoontology.org/schemes#")
XEOSH = Namespace("https://xeoontology.org/shapes#")
SH = Namespace("http://www.w3.org/ns/shacl#")
LAYERS = set(gen_profile.LAYERS)
SHAPES = os.path.join("shapes", "xeo-shapes.ttl")
PROFILES = os.path.join("shapes", "profiles")  # optional SHACL profiles, one file each
MAPPINGS = "mappings"  # per-tool vendor schemes; one key in per_module holds them all
MATCHES = (SKOS.exactMatch, SKOS.closeMatch, SKOS.narrowMatch, SKOS.broadMatch, SKOS.relatedMatch)
CONFIDENCES = {"documented", "inferred", "verified"}
STATUSES = {"core", "extension", "draft"}
TERM_KINDS = (OWL.Class, OWL.ObjectProperty, OWL.DatatypeProperty)
POINTERS = (RDFS.domain, RDFS.range, RDFS.subClassOf, RDFS.subPropertyOf,
            XEO.domainIncludes, XEO.rangeIncludes, XEO.fillsSlot)


class Report:
    def __init__(self) -> None:
        self.failures = 0

    def section(self, title: str, problems: list[str], ok: str) -> None:
        if problems:
            self.failures += len(problems)
            print(f"FAIL  {title}")
            for p in problems:
                print(f"        {p}")
        else:
            print(f"ok    {title}: {ok}")


def local(iri) -> str:
    return str(iri).split("#", 1)[1]


def in_xeo(iri) -> bool:
    return isinstance(iri, URIRef) and str(iri).startswith(str(XEO))


def modules() -> list[str]:
    return sorted(os.path.basename(p) for p in glob.glob(os.path.join(HERE, "xeo-*.ttl")))


def mapping_files() -> list[str]:
    """mappings/<tool>.ttl, as repo-relative paths. A leading underscore marks a template."""
    return gen_schemes.mapping_files()


# --- 1. parse ----------------------------------------------------------------

def parse_all(report: Report):
    g = Graph()
    per_module: dict[str, Graph] = {}
    problems = []
    for name in modules() + [SHAPES]:
        mg = Graph()
        try:
            mg.parse(os.path.join(HERE, name), format="turtle")
        except Exception as exc:  # a parse error is the finding
            problems.append(f"{name}: {exc}")
            continue
        per_module[name] = mg
        if name != SHAPES:
            g += mg
    n_ontology = len(g)
    # The mappings are checked with the ontology (their concepts point into it)
    # but are not modules: no version, no terms of their own.
    mappings = Graph()
    for name in mapping_files():
        mg = Graph()
        try:
            mg.parse(os.path.join(HERE, name), format="turtle")
        except Exception as exc:
            problems.append(f"{name}: {exc}")
            continue
        for s in mg.subjects(RDF.type, None):
            if in_xeo(s):
                problems.append(f"{name} declares xeo:{local(s)}; a mapping may not declare an XEO term")
        mappings += mg
    # Nothing in the ontology may point at a mapping.
    mapped = set(mappings.subjects(RDF.type, SKOS.Concept)) | set(mappings.subjects(RDF.type, SKOS.ConceptScheme))
    for s, p, o in g:
        if o in mapped:
            problems.append(f"{s} points at {o}, which is a mapping; the ontology may not depend on one")
    per_module[MAPPINGS] = mappings
    g += mappings
    report.section("parse", problems,
                   f"{len(modules())} modules + shapes, {n_ontology} ontology triples; "
                   f"{len(mapping_files())} mapping files, {len(mappings)} triples")
    return g, per_module


# --- 2. terms ----------------------------------------------------------------

def declared(g: Graph) -> dict[URIRef, URIRef]:
    """Every xeo: subject that is declared as something, with its kind."""
    out = {}
    for kind in TERM_KINDS + (OWL.AnnotationProperty, OWL.Ontology, OWL.NamedIndividual):
        for s in g.subjects(RDF.type, kind):
            if in_xeo(s):
                out.setdefault(s, kind)
    return out


def check_terms(report: Report, g: Graph, per_module: dict[str, Graph]) -> dict:
    terms = declared(g)
    problems = []
    counts = {}
    for kind in TERM_KINDS:
        members = sorted((s for s, k in terms.items() if k == kind), key=local)
        counts[local(kind)] = len(members)
        for s in members:
            name = "xeo:" + local(s)
            if g.value(s, RDFS.label) is None:
                problems.append(f"{name} has no rdfs:label")
            if g.value(s, DCTERMS.description) is None:
                problems.append(f"{name} has no dct:description")
            layers = {str(o) for o in g.objects(s, XEO.xeoLayer)}
            if not layers:
                problems.append(f"{name} has no xeo:xeoLayer")
            elif len(layers) > 1 or not layers <= LAYERS:
                problems.append(f"{name} has xeo:xeoLayer {sorted(layers)}; expected one of {sorted(LAYERS)}")
            elif layers == {"observation"} and g.value(s, XEO.groundedIn) is None:
                problems.append(f"{name} is an observation and names no xeo:groundedIn")
            if len(set(g.objects(s, RDFS.label))) > 1:
                problems.append(f"{name} has more than one rdfs:label")
            if len(set(g.objects(s, DCTERMS.description))) > 1:
                problems.append(f"{name} has more than one dct:description")
            kinds = [k for k in TERM_KINDS if (s, RDF.type, k) in g]
            if len(kinds) > 1:
                problems.append(f"{name} is declared as more than one kind of term")
    for s, kind in terms.items():
        if kind == OWL.AnnotationProperty and g.value(s, RDFS.comment) is None:
            problems.append(f"xeo:{local(s)} (annotation property) has no rdfs:comment")
    # Nothing may point at an undeclared xeo: term, or describe one.
    for s, p, o in g:
        if p in POINTERS and in_xeo(o) and o not in terms:
            problems.append(f"{s} {local(p) if in_xeo(p) else p} points at undeclared xeo:{local(o)}")
    for s in set(g.subjects()):
        if in_xeo(s) and s not in terms:
            problems.append(f"xeo:{local(s)} is described but never declared")
    versions = {}
    for name, mg in per_module.items():
        for ont in mg.subjects(RDF.type, OWL.Ontology):
            versions[name] = str(mg.value(ont, OWL.versionInfo))
    for name in modules():
        if name not in versions:
            problems.append(f"{name} has no owl:Ontology header")
    if len(set(versions.values())) > 1:
        problems.append(f"modules disagree on owl:versionInfo: {versions}")
    report.section(
        "terms", problems,
        f"{counts['Class']} classes, {counts['ObjectProperty']} object properties, "
        f"{counts['DatatypeProperty']} datatype properties, all labelled, described, layered and, if observations, grounded; "
        f"version {next(iter(versions.values()), '?')}")
    return terms


# --- 3. schemes --------------------------------------------------------------

def check_vendor_concept(g: Graph, terms: dict, concepts: set, scheme, c) -> list[str]:
    """A crosswalk concept: the vendor's exact field, the slot it fills, and how that is known."""
    problems = []
    if g.value(c, SKOS.notation) is None:
        problems.append(f"{c} has no skos:notation")
    if not local(c).startswith(local(scheme) + "-"):
        problems.append(f"{c} is not named <scheme>-<field>")
    slots = list(g.objects(c, XEO.fillsSlot))
    if not slots:
        problems.append(f"{c} has no xeo:fillsSlot")
    for slot in slots:
        if slot not in terms:
            problems.append(f"{c} fills undeclared slot {slot}")
    kinds = [p for p in MATCHES if g.value(c, p) is not None]
    if len(kinds) != 1:
        problems.append(f"{c} needs exactly one kind of SKOS match, has {len(kinds)}")
    for p in kinds:
        for target in g.objects(c, p):
            if target not in terms and target not in concepts:
                problems.append(f"{c} matches undeclared {target}")
    if g.value(c, SKOS.scopeNote) is None:
        problems.append(f"{c} has no skos:scopeNote")
    source = g.value(c, DCTERMS.source)
    if source is None or "(read " not in str(source):
        problems.append(f"{c} has no dct:source with a read date")
    confidence = {str(o) for o in g.objects(c, XEO.mappingConfidence)}
    if len(confidence) != 1 or not confidence <= CONFIDENCES:
        problems.append(f"{c} needs one xeo:mappingConfidence from {sorted(CONFIDENCES)}")
    return problems


def check_schemes(report: Report, g: Graph, terms: dict, per_module: dict) -> set[URIRef]:
    problems = []
    concepts = set(g.subjects(RDF.type, SKOS.Concept))
    schemes = set(g.subjects(RDF.type, SKOS.ConceptScheme))
    vendor_graph = per_module.get(MAPPINGS, Graph())
    vendor = set(vendor_graph.subjects(RDF.type, SKOS.ConceptScheme))
    for scheme in sorted(schemes, key=str):
        for p in (SKOS.prefLabel, DCTERMS.description, DCTERMS.source):
            if g.value(scheme, p) is None:
                problems.append(f"{scheme} has no {p}")
        if scheme in vendor:
            # A crosswalk: the concept fills a slot, not the scheme, and a vendor
            # may reuse one field name in two reports, so codes may repeat.
            for c in sorted(g.subjects(SKOS.inScheme, scheme), key=str):
                if c in concepts:
                    problems += check_vendor_concept(g, terms, concepts, scheme, c)
            continue
        slot = g.value(scheme, XEO.fillsSlot)
        if slot is None:
            problems.append(f"{scheme} has no xeo:fillsSlot")
        elif slot not in terms:
            problems.append(f"{scheme} fills undeclared slot {slot}")
        seen = {}
        for c in g.subjects(SKOS.inScheme, scheme):
            if c not in concepts:
                continue
            code = g.value(c, SKOS.notation)
            if code is None:
                problems.append(f"{c} has no skos:notation")
            elif str(code) in seen:
                problems.append(f"{scheme} has code '{code}' twice")
            else:
                seen[str(code)] = c
            if code is not None and local(c) != f"{local(scheme)}-{code}":
                problems.append(f"{c} is not named <scheme>-<notation>")
            if g.value(c, XEO.mappingConfidence) is not None:
                problems.append(f"{c} carries a mapping confidence outside {MAPPINGS}/")
    for c in sorted(concepts, key=str):
        if g.value(c, SKOS.inScheme) is None:
            problems.append(f"{c} is in no scheme")
        for p in (SKOS.prefLabel, SKOS.definition):
            if g.value(c, p) is None:
                problems.append(f"{c} has no {p}")
    n_vendor = sum(1 for c in concepts if g.value(c, SKOS.inScheme) in vendor)
    report.section(
        "schemes", problems,
        f"{len(schemes) - len(vendor)} reference schemes, {len(concepts) - n_vendor} concepts; "
        f"{len(vendor)} vendor schemes, {n_vendor} mapped fields")
    return concepts


# --- 3b. status, deprecation, metrics ----------------------------------------

def check_status(report: Report, g: Graph, per_module: dict, terms: dict, concepts: set) -> None:
    from pyshacl import validate as shacl_validate

    problems = []
    extension = 0
    for s, o in g.subject_objects(XEO.termStatus):
        if str(o) not in STATUSES:
            problems.append(f"{s} has xeo:termStatus '{o}'; expected one of {sorted(STATUSES)}")
        extension += str(o) == "extension" and s in terms
    deprecated = sorted(s for s in g.subjects(OWL.deprecated, None)
                        if str(g.value(s, OWL.deprecated)).lower() == "true")
    for s in deprecated:
        if s not in terms and s not in concepts:
            problems.append(f"{s} is deprecated but no longer declared; deprecation alone never removes a term")
        targets = list(g.objects(s, RDFS.seeAlso))
        if not targets:
            problems.append(f"{s} is deprecated and names no replacement in rdfs:seeAlso")
        for t in targets:
            if (in_xeo(t) and t not in terms) or (str(t).startswith(str(XEOS)) and t not in concepts):
                problems.append(f"{s} is replaced by undeclared {t}")
            if (t, OWL.deprecated, None) in g:
                problems.append(f"{s} is replaced by {t}, which is itself deprecated")
    # The codes consumers already store must resolve to a Metric under the same code.
    metrics = {str(g.value(c, SKOS.notation)): c for c in g.subjects(SKOS.inScheme, XEOS.metric)
               if (c, RDF.type, XEO.Metric) in g}
    for c in sorted(g.subjects(SKOS.inScheme, XEOS.objectiveMetric), key=str):
        code = str(g.value(c, SKOS.notation))
        twin = metrics.get(code)
        if twin is None:
            problems.append(f"{c}: code '{code}' has no xeo:Metric in xeos:metric")
        elif (c, SKOS.exactMatch, twin) not in g:
            problems.append(f"{c} is not skos:exactMatch {twin}")
    for c in sorted(g.subjects(SKOS.inScheme, XEOS.metric), key=str):
        if (c, RDF.type, SKOS.Concept) in g and (c, RDF.type, XEO.Metric) not in g:
            problems.append(f"{c} is in xeos:metric and is not an xeo:Metric")
    # Every published Metric obeys the rules the shapes state.
    shapes = per_module.get(SHAPES)
    published = Graph()
    for name in ("xeo-schemes.ttl", MAPPINGS):
        published += per_module.get(name, Graph())
    if shapes is not None:
        conforms, results, _ = shacl_validate(published, shacl_graph=shapes, ont_graph=g,
                                              inference="none", advanced=False)
        if not conforms:
            for r in results.subjects(RDF.type, SH.ValidationResult):
                problems.append(f"{results.value(r, SH.focusNode)} — {results.value(r, SH.resultMessage)}")
    report.section(
        "status", problems,
        f"{extension} extension terms, {len(deprecated)} advisory deprecations each with a replacement; "
        f"{len(metrics)} Metrics conform, and all {len(list(g.subjects(SKOS.inScheme, XEOS.objectiveMetric)))} "
        f"earlier metric codes resolve")


# --- 4. context --------------------------------------------------------------

def check_context(report: Report, g: Graph, terms: dict) -> None:
    problems = []
    with open(os.path.join(HERE, "context.jsonld"), encoding="utf-8") as fh:
        pairs = json.load(fh, object_pairs_hook=list)
    ctx_pairs = dict(pairs)["@context"]
    keys = [k for k, _ in ctx_pairs]
    for k in sorted({k for k in keys if keys.count(k) > 1}):
        problems.append(f"context.jsonld defines '{k}' more than once")
    ctx = dict(ctx_pairs)
    mapped = {}
    for key, value in ctx.items():
        target = dict(value).get("@id") if isinstance(value, list) else value
        if isinstance(target, str) and target.startswith("xeo:"):
            mapped[key] = target[4:]
    expect = {local(s): kind for s, kind in terms.items()
              if kind in TERM_KINDS or kind == OWL.NamedIndividual}
    for name in sorted(expect):
        if mapped.get(name) != name:
            problems.append(f"context.jsonld does not map '{name}' to xeo:{name}")
    for key, target in sorted(mapped.items()):
        if URIRef(XEO[target]) not in terms:
            problems.append(f"context.jsonld maps '{key}' to undeclared xeo:{target}")
    for name, kind in expect.items():
        value = ctx.get(name)
        spec = dict(value) if isinstance(value, list) else {}
        if kind == OWL.ObjectProperty and spec.get("@type") != "@id":
            problems.append(f"context.jsonld: object property '{name}' must be typed @id")
        if kind == OWL.DatatypeProperty:
            rng = g.value(URIRef(XEO[name]), RDFS.range)
            want = gen_profile.short(rng) if rng is not None else "xsd:string"
            got = spec.get("@type", "xsd:string")
            if got != want:
                problems.append(f"context.jsonld: '{name}' is {got}, the ontology says {want}")
    report.section("context", problems, f"context.jsonld covers all {len(expect)} terms")


# --- 5. generated files ------------------------------------------------------

def check_generated(report: Report) -> None:
    problems = []
    expected = dict(gen_profile.outputs())
    expected["schemes.json"] = gen_schemes.render()
    expected[os.path.join("xeo", "index.html")] = gen_docs.render()
    for rel, want in sorted(expected.items()):
        path = os.path.join(HERE, rel)
        if not os.path.exists(path):
            problems.append(f"{rel} is missing — run its generator")
            continue
        with open(path, encoding="utf-8") as fh:
            if fh.read() != want:
                problems.append(f"{rel} is stale — regenerate it (tools/gen_*.py) and commit")
    report.section("generated", problems, f"{len(expected)} generated files are up to date")


# --- 6. examples -------------------------------------------------------------

def load_jsonld(path: str) -> Graph:
    """Parse a JSON-LD file with its relative contexts read from disk, not the network."""
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    ctx = doc.get("@context")
    items = ctx if isinstance(ctx, list) else [ctx]
    resolved = []
    for item in items:
        if isinstance(item, str) and "://" not in item:
            with open(os.path.normpath(os.path.join(os.path.dirname(path), item)), encoding="utf-8") as fh:
                resolved.append(json.load(fh)["@context"])
        else:
            resolved.append(item)
    doc["@context"] = resolved
    g = Graph()
    g.parse(data=json.dumps(doc), format="json-ld")
    return g


def undeclared_in(data: Graph, terms: dict, concepts: set) -> list[str]:
    out = set()
    for s, p, o in data:
        for node, role in ((p, "property"), (o, "value")):
            if in_xeo(node) and node not in terms:
                out.add(f"uses undeclared xeo:{local(node)} as a {role}")
            if isinstance(node, URIRef) and str(node).startswith(str(XEOS)) and node not in concepts:
                out.add(f"uses undeclared concept xeos:{local(node)}")
    return sorted(out)


def run_cases(shapes: Graph, valid: list[str], invalid: list[str], g: Graph, reference: Graph,
              terms: dict, concepts: set, also: Graph | None = None):
    """Hold data files to a shapes graph: the valid ones conform, the invalid ones
    break exactly the shapes they say they break, and every shape has a failing case.

    `also` is a second shapes graph the valid files must conform to as well (the
    base shapes, when `shapes` is an optional profile).
    Returns (problems, triples in the valid files, rules fired, shape names).
    """
    from pyshacl import validate as shacl_validate

    problems = []
    conform_to = shapes + also if also is not None else shapes
    triples = 0
    for path in valid:
        rel = os.path.relpath(path, HERE)
        try:
            data = load_jsonld(path)
        except Exception as exc:
            problems.append(f"{rel}: {exc}")
            continue
        triples += len(data)
        if not len(data):
            problems.append(f"{rel}: parsed to no triples")
        problems += [f"{rel} {m}" for m in undeclared_in(data, terms, concepts)]
        conforms, results, _ = shacl_validate(data + reference, shacl_graph=conform_to, ont_graph=g,
                                              inference="none", advanced=False)
        if not conforms:
            for r in results.subjects(RDF.type, SH.ValidationResult):
                problems.append(f"{rel}: {results.value(r, SH.focusNode)} — "
                                f"{results.value(r, SH.resultMessage)}")
    fired_total = 0
    exercised = set()
    for path in invalid:
        rel = os.path.relpath(path, HERE)
        data = load_jsonld(path)
        expected = {(s, str(o)) for s, o in data.subject_objects(XEOSH.expectedViolation)}
        exercised |= {shape for _, shape in expected}
        data.remove((None, XEOSH.expectedViolation, None))
        problems += [f"{rel} {m}" for m in undeclared_in(data, terms, concepts)]
        _, results, _ = shacl_validate(data + reference, shacl_graph=shapes, ont_graph=g,
                                       inference="none", advanced=False)
        fired = set()
        for r in results.subjects(RDF.type, SH.ValidationResult):
            shape = results.value(r, SH.sourceShape)
            # A property shape is a blank node; report the node shape that owns it.
            owner = next(shapes.subjects(SH.property, shape), shape)
            fired.add((results.value(r, SH.focusNode), local(owner)))
        fired_total += len(fired)
        for focus, shape in sorted(expected - fired, key=str):
            problems.append(f"{rel}: {focus} should break {shape} and does not")
        for focus, shape in sorted(fired - expected, key=str):
            problems.append(f"{rel}: {focus} breaks {shape}, which the file does not expect")
    all_shapes = {local(s) for s in shapes.subjects(RDF.type, SH.NodeShape)}
    for shape in sorted(all_shapes - exercised):
        problems.append(f"shape {shape} has no failing case in its invalid/ folder")
    return problems, triples, fired_total, all_shapes


def check_examples(report: Report, g: Graph, per_module: dict, terms: dict, concepts: set) -> None:
    shapes = per_module.get(SHAPES)
    if shapes is None:
        report.section("examples", ["shapes did not parse; examples not checked"], "")
        return
    # An example points at published concepts (xeos:metric-ctr) without restating
    # them. A rule that reads through such a pointer, like "a reading of a
    # currency metric names its currency", needs the concept's own triples in the
    # graph being validated, so the reference schemes are validated with it.
    reference = per_module.get("xeo-schemes.ttl", Graph())
    valid = sorted(glob.glob(os.path.join(HERE, "examples", "*.jsonld")))
    invalid = sorted(glob.glob(os.path.join(HERE, "examples", "invalid", "*.jsonld")))
    problems = [] if valid else ["no examples/*.jsonld found"]
    found, triples, fired_total, all_shapes = run_cases(shapes, valid, invalid, g, reference, terms, concepts)
    report.section(
        "examples", problems + found,
        f"{len(valid)} valid ({triples} triples) conform to {len(all_shapes)} shapes; "
        f"{len(invalid)} invalid break the {fired_total} rules they should")


# --- 6b. optional profiles -----------------------------------------------------

def check_profiles(report: Report, g: Graph, per_module: dict, terms: dict, concepts: set) -> None:
    """Optional SHACL profiles: one team's operating rules, kept out of the base shapes.

    A profile binds only whoever loads it, so the examples in examples/ are never
    held to one. Each profile has its own test data in examples/profiles/<name>/.
    """
    paths = sorted(glob.glob(os.path.join(HERE, PROFILES, "*.ttl")))
    if not paths:
        return
    base = per_module.get(SHAPES)
    reference = per_module.get("xeo-schemes.ttl", Graph())
    versions = {str(mg.value(ont, OWL.versionInfo)) for name, mg in per_module.items()
                if name not in (SHAPES, MAPPINGS) for ont in mg.subjects(RDF.type, OWL.Ontology)}
    problems, lines = [], []
    for path in paths:
        rel = os.path.relpath(path, HERE)
        name = os.path.splitext(os.path.basename(path))[0]
        profile = Graph()
        try:
            profile.parse(path, format="turtle")
        except Exception as exc:
            problems.append(f"{rel}: {exc}")
            continue
        for s, p, o in profile:
            if in_xeo(s):
                problems.append(f"{rel} describes xeo:{local(s)}; a profile constrains terms and may not declare or describe one")
            for node in (p, o):
                if in_xeo(node) and node not in terms:
                    problems.append(f"{rel} names undeclared xeo:{local(node)}")
        stated = {str(profile.value(ont, OWL.versionInfo)) for ont in profile.subjects(RDF.type, OWL.Ontology)}
        if stated != versions:
            problems.append(f"{rel} carries owl:versionInfo {sorted(stated)}; the modules carry {sorted(versions)}")
        folder = os.path.join(HERE, "examples", "profiles", name)
        valid = sorted(glob.glob(os.path.join(folder, "*.jsonld")))
        invalid = sorted(glob.glob(os.path.join(folder, "invalid", "*.jsonld")))
        if not valid:
            problems.append(f"{rel}: no conforming data in examples/profiles/{name}/")
        found, _, fired_total, all_shapes = run_cases(profile, valid, invalid, g, reference, terms, concepts, also=base)
        problems += found
        lines.append(f"{name}: {len(all_shapes)} shapes, {len(valid)} valid conform, "
                     f"{len(invalid)} invalid break the {fired_total} rules they should")
    report.section("profiles", problems, f"{len(paths)} optional ({'; '.join(lines)})")


# --- 6c. gtm loader -----------------------------------------------------------


def cypher_graph_names(script: str) -> tuple[set[str], set[str], set[str]]:
    """Read the example's static patterns and graph property access.

    This is not a Cypher grammar. It handles static labels, types and property
    maps, named graph variables and WITH aliases (including coalesce and
    head(collect(...))) and SET maps. It does not handle dynamic keys, dynamic
    labels or map projections, and it reads a backtick-quoted name as a failure.
    A CALL subquery shares its statement's scope here, which over-approximates
    and so cannot let a key through. Keep the example in that subset. Strings
    are masked before comments, so a URL or Message-ID cannot become syntax.
    Parameter maps and UNWIND rows are not graph variables.
    """
    token = re.compile(r"'(?:\\.|''|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|//[^\n]*|/\*.*?\*/", re.S)
    labels, types, keys = set(), set(), set()
    clean = token.sub(lambda m: ' ' * len(m[0]), script)
    if '`' in clean:
        # Backtick-quoted names would slip past these patterns; the example uses none.
        keys.add('`backtick-quoted name`')
    # A variable starts with a letter or underscore, so a list index ([0]) is not one.
    # A node may carry several labels, (n:A:B); every one is read.
    node = re.compile(r'(?<![\w$])\(\s*([A-Za-z_]\w*)?((?:\s*:\s*\w+)*)\s*(?=[{)])')
    rel = re.compile(r'\[\s*([A-Za-z_]\w*)?((?:\s*:\s*\w+)*)\s*(?=[{\]])')
    for statement in clean.split(';'):
        graph_vars, patterns = set(), []
        for pattern, found in ((node, labels), (rel, types)):
            for hit in pattern.finditer(statement):
                var, names = hit.groups()
                if var:
                    graph_vars.add(var)
                found.update(re.findall(r'\w+', names or ''))
                patterns.append(hit.end())
        # Propagate graph aliases, never aliases of parameter/row maps.
        alias = re.compile(r'(?<![\w$.])(\b\w+|coalesce\([^()]*\)|head\(collect\(\s*\w+\s*\)\))\s+AS\s+(\w+)', re.I)
        changed = True
        while changed:
            changed = False
            for expression, name in alias.findall(statement):
                inputs = {w for w in re.findall(r'\b\w+\b', expression)
                          if w.lower() not in {'coalesce', 'head', 'collect', 'null', 'true', 'false'}}
                if inputs and inputs <= graph_vars and name not in graph_vars:
                    graph_vars.add(name)
                    changed = True
        # SET n:Label and REMOVE n:Label name labels outside a pattern. A relationship
        # variable in brackets is a type, read above, so it is skipped here.
        for hit in re.finditer(r'(?<![\w$.])(\w+)((?:\s*:\s*\w+)+)', statement):
            before = statement[:hit.start()].rstrip()
            if hit[1] in graph_vars and not before.endswith(('[', '(')):
                labels.update(re.findall(r'\w+', hit[2]))
        # SET n = {...} and SET n += {...} write every key of the map.
        for var, body in re.findall(r'(?<![\w$.])(\w+)\s*\+?=\s*\{([^{}]*)\}', statement):
            if var in graph_vars:
                keys.update(re.findall(r'\b(\w+)\s*:', body))
        for var, key in re.findall(r'(?<![\w$.])(\w+)\s*\.\s*(\w+)', statement):
            if var in graph_vars:
                keys.add(key)
        # Each pattern ends just before its closing delimiter or property map.
        for end in patterns:
            if statement[end:end + 1] != '{':
                continue
            depth, pos = 1, end + 1
            while pos < len(statement) and depth:
                depth += (statement[pos] == '{') - (statement[pos] == '}')
                pos += 1
            keys.update(re.findall(r'\b(\w+)\s*:', statement[end + 1:pos - 1]))
    return labels, types, keys


def check_gtm_loader(report: Report, terms: dict) -> None:
    problems = []
    # The parser must catch the evasions a review found (2026-12-23).
    for probe, key in (("MATCH (a:Person)-[r]->(b:Person) SET r.probeKey = 1", 'probeKey'),
                       ("MATCH (n:Person) WITH coalesce(n, null) AS p SET p.probeKey = 1", 'probeKey'),
                       ("MATCH (n:Person) WITH HEAD(COLLECT(n)) AS p SET p.probeKey = 1", 'probeKey'),
                       ("MATCH (n:Person) SET n += {probeKey: 1}", 'probeKey'),
                       ("MATCH (n:Person) SET n = {probeKey: 1}", 'probeKey'),
                       ("MATCH (n:Person) SET n.`probeKey` = 1", '`backtick-quoted name`'),
                       ("MERGE (p:Person:ProbeLabel {probeKey: 1})", 'probeKey')):
        if key not in cypher_graph_names(probe)[2]:
            problems.append(f'gtm loader parser misses {key} in: {probe}')
    for probe in ("MERGE (p:Person:ProbeLabel {id: 1})", "MATCH (p:Person) SET p:ProbeLabel",
                  "MATCH (p:Person) REMOVE p : ProbeLabel"):
        if 'ProbeLabel' not in cypher_graph_names(probe)[0]:
            problems.append(f'gtm loader parser misses label ProbeLabel in: {probe}')
    with open(os.path.join(HERE, 'neo4j-profile.json'), encoding='utf-8') as fh:
        profile = json.load(fh)
    with open(os.path.join(HERE, 'mappings', 'README.md'), encoding='utf-8') as fh:
        readme = fh.read()
    # Vendor labels must be listed as table cells, not merely mentioned in prose.
    vendor_labels = set(re.findall(r'\|\s*`([A-Z][A-Z0-9]*_[A-Z][A-Za-z0-9]*)`\s*\|', readme))
    with open(os.path.join(HERE, 'examples', 'gtm', 'load.cypher'), encoding='utf-8') as fh:
        labels, types, keys = cypher_graph_names(fh.read())
    for label in sorted(labels - set(profile['labels'])):
        if not re.fullmatch(r'[A-Z][A-Z0-9]*_[A-Z][A-Za-z0-9]*', label) or label not in vendor_labels:
            problems.append(f'load.cypher: undeclared or unlisted label {label}')
    for name in sorted(types - set(profile['relationshipTypes'])):
        problems.append(f'load.cypher: unknown relationship type {name}')
    for key in sorted(keys - set(profile['properties']) - {'id'}):
        problems.append(f'load.cypher: unknown graph property key {key}')
    with open(os.path.join(HERE, 'examples', 'gtm', 'tables.sql'), encoding='utf-8') as fh:
        sql = fh.read()
    for term in re.findall(r'--\s*xeo:(\w+)', sql):
        if XEO[term] not in terms:
            problems.append(f'tables.sql: undeclared term {term}')
    # The sketch uses one column per line. Table constraints are not columns;
    # this deliberately does not parse arbitrary SQL or inline CREATE TABLEs.
    in_table, columns = False, 0
    for number, line in enumerate(sql.splitlines(), 1):
        if re.match(r'CREATE TABLE\s', line, re.I):
            in_table = True
            continue
        if line.startswith(');'):
            in_table = False
        if not in_table or not re.match(r'\s+\w+\s+\w+', line):
            continue
        if re.match(r'\s*(CHECK|UNIQUE|FOREIGN|PRIMARY|CONSTRAINT|EXCLUDE)\b', line, re.I):
            continue
        columns += 1
        if not re.search(r'--\s*(?:xeo:\w+|implementation)\s*$', line):
            problems.append(f'tables.sql:{number}: column lacks an XEO or implementation comment')
    report.section('gtm loader', problems,
                   f'{len(labels)} labels, {len(types)} relationship types, {len(keys)} property keys; '
                   f'{columns} SQL columns annotated')


# --- 2b. modules -------------------------------------------------------------

CORE = "xeo-core.ttl"
NOT_MODULES = {"xeo-schemes.ttl", "xeo-align.ttl", SHAPES, MAPPINGS}
HARD_POINTERS = (RDFS.domain, RDFS.range, RDFS.subClassOf, RDFS.subPropertyOf)


def check_modules(report: Report, per_module: dict[str, Graph]) -> None:
    """Every module needs only core.

    Core may not point at an add-on's term with a domain, range, subclass or
    subproperty link: core loads alone. An open list (domainIncludes,
    rangeIncludes) may name an add-on's term, since it only says what else may
    appear. An add-on pointing at another add-on is an optional link, which works
    when both are loaded; those are listed, not failed.
    """
    home = {}
    for name, mg in per_module.items():
        if name in NOT_MODULES:
            continue
        for s, o in mg.subject_objects(RDF.type):
            if in_xeo(s) and o != OWL.Ontology:
                home.setdefault(s, name)
    problems, optional = [], set()
    for name, mg in per_module.items():
        if name in NOT_MODULES:
            continue
        for s, p, o in mg:
            if p not in HARD_POINTERS or o not in home or home[o] in (name, CORE):
                continue
            link = f"xeo:{local(s)} {local(p)} xeo:{local(o)} ({home[o]})"
            if name == CORE:
                problems.append(f"core points at an add-on: {link}")
            else:
                optional.add(f"{name}: {link}")
    addons = sorted(set(home.values()) - {CORE})
    # Tombstones: a removed term is no longer declared; its replacements are.
    tomb_path = os.path.join(HERE, "tombstones.json")
    if os.path.exists(tomb_path):
        with open(tomb_path, encoding="utf-8") as fh:
            tombs = json.load(fh)
        declared_terms = {local(s) for s in home}
        for e in tombs.get("terms", []):
            if e["term"] in declared_terms:
                problems.append(f"tombstones.json says xeo:{e['term']} was removed, but a module still declares it")
            for r in e.get("useInstead", []):
                if r not in declared_terms:
                    problems.append(f"tombstones.json points xeo:{e['term']} at xeo:{r}, which no module declares")
        for e in tombs.get("files", []):
            if os.path.exists(os.path.join(HERE, e["file"])):
                problems.append(f"tombstones.json says {e['file']} was removed, but it is still here")
    report.section("modules", problems,
                   f"core loads alone; {len(addons)} add-ons, each needing only core")
    if optional:
        print(f"note  {len(optional)} optional links between add-ons (they work when both are loaded):")
        for line in sorted(optional):
            print(f"        {line}")


def note_drafts(g: Graph, terms: dict) -> None:
    """List the draft terms, and for each draft class the example that loads it.

    A class is marked draft until an example file loads it (0.7 plan of record).
    This reports which do; it fails nothing, because lifting the mark is the
    maintainer's call.
    """
    draft = sorted((s for s, o in g.subject_objects(XEO.termStatus)
                    if str(o) == "draft" and s in terms), key=local)
    if not draft:
        return
    classes = [s for s in draft if terms[s] == OWL.Class]
    loaded: dict[URIRef, list[str]] = {}
    for path in sorted(glob.glob(os.path.join(HERE, "examples", "*.jsonld"))):
        try:
            used = set(load_jsonld(path).objects(None, RDF.type))
        except Exception:  # an example that does not parse is check 6's finding
            continue
        for c in classes:
            if c in used:
                loaded.setdefault(c, []).append(os.path.relpath(path, HERE))
    print(f"note  {len(draft)} draft terms, {len(classes)} of them classes; "
          f"{len(loaded)} of the classes are loaded by an example:")
    for c in classes:
        print(f"        xeo:{local(c)}: {', '.join(loaded[c]) if c in loaded else 'loaded by no example'}")


def main() -> int:
    report = Report()
    g, per_module = parse_all(report)
    terms = check_terms(report, g, per_module)
    check_modules(report, per_module)
    concepts = check_schemes(report, g, terms, per_module)
    check_status(report, g, per_module, terms, concepts)
    check_context(report, g, terms)
    check_generated(report)
    check_examples(report, g, per_module, terms, concepts)
    check_profiles(report, g, per_module, terms, concepts)
    check_gtm_loader(report, terms)
    note_drafts(g, terms)
    print()
    if report.failures:
        print(f"FAILED: {report.failures} problem(s)")
        return 1
    print("PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
