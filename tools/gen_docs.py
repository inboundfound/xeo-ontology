#!/usr/bin/env python3
"""Generate xeo/index.html — human-readable docs for the XEO ontology.

Reads the xeo-*.ttl modules and emits ONE self-contained HTML page. Because XEO
uses a hash namespace (…/xeo#Term), the whole ontology is a single document and
each term is a #fragment within it — so giving every term an ``id`` here is what
makes its IRI resolve (…/xeo#Gap scrolls to the Gap section).

Requires rdflib (``pip install rdflib``).
Usage:  python tools/gen_docs.py        # writes xeo/index.html
"""
import html
import os
from rdflib import Graph, RDF, RDFS, OWL, URIRef
from rdflib.namespace import DCTERMS

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NS = "https://xeoontology.org/xeo#"
MODULES = [
    "xeo-core.ttl", "xeo-visibility.ttl", "xeo-analysis.ttl", "xeo-sales.ttl",
    "xeo-attribution.ttl", "xeo-attribution-sales.ttl",
    "xeo-work.ttl", "xeo-decision.ttl", "xeo-agentic.ttl",
    "xeo-experiments.ttl", "xeo-knowledge.ttl", "xeo-design.ttl", "xeo-align.ttl",
]
EPI = URIRef(NS + "xeoLayer")
GROUNDED = URIRef(NS + "groundedIn")
STORE = URIRef(NS + "canonicalStore")
DOMAIN_INCLUDES = URIRef(NS + "domainIncludes")
RANGE_INCLUDES = URIRef(NS + "rangeIncludes")
TERM_STATUS = URIRef(NS + "termStatus")

PREFIXES = {
    NS: "xeo:",
    "https://xeoontology.org/schemes#": "xeos:",
    "https://schema.org/": "schema:",
    "http://www.w3.org/ns/prov#": "prov:",
    "http://www.w3.org/2004/02/skos/core#": "skos:",
    "http://www.w3.org/2001/XMLSchema#": "xsd:",
    "http://www.w3.org/2000/01/rdf-schema#": "rdfs:",
    "http://purl.org/dc/terms/": "dct:",
}
LAYERS = ["entity", "episode", "observation", "derivation", "interpretation", "norm"]
LAYER_HUE = {  # the stratigraphic palette
    "entity": "#718096", "episode": "#319795", "observation": "#38A169",
    "derivation": "#805AD5", "interpretation": "#DD6B20", "norm": "#D69E2E",
}


def qname(uri):
    s = str(uri)
    for base, pre in PREFIXES.items():
        if s.startswith(base):
            return pre + s[len(base):]
    return s


def local(uri):
    return str(uri).split("#")[-1].split("/")[-1]


def link(uri):
    s = str(uri)
    if s.startswith(NS):
        return f'<a href="#{local(uri)}">{html.escape(qname(uri))}</a>'
    return f'<a href="{html.escape(s)}" class="ext">{html.escape(qname(uri))}</a>'


def render():
    """xeo/index.html as a string (tools/validate.py diffs against this)."""
    g = Graph()
    origin = {}
    for m in MODULES:
        mg = Graph()
        mg.parse(os.path.join(HERE, m), format="turtle")
        for s in set(mg.subjects()):
            if str(s).startswith(NS) and s not in origin:
                origin[s] = m
        g += mg

    def val(s, p):
        o = g.value(s, p)
        return str(o) if o is not None else None

    def render(term):
        lbl = val(term, RDFS.label) or local(term)
        layer = val(term, EPI)
        desc = val(term, DCTERMS.description) or val(term, RDFS.comment) or ""
        rows = []
        dom = list(g.objects(term, RDFS.domain))
        rng = list(g.objects(term, RDFS.range))
        sc = list(g.objects(term, RDFS.subClassOf))
        sp = list(g.objects(term, RDFS.subPropertyOf))
        # A term can have several alignments; graph iteration order is not stable.
        cm = sorted(g.objects(term, URIRef("http://www.w3.org/2004/02/skos/core#closeMatch")), key=str)
        sa = sorted(g.objects(term, RDFS.seeAlso), key=str)
        di = list(g.objects(term, DOMAIN_INCLUDES))
        ri = list(g.objects(term, RANGE_INCLUDES))
        gr = val(term, GROUNDED)
        st = val(term, STORE)
        if dom: rows.append(("domain", " · ".join(link(x) for x in dom)))
        if di:  rows.append(("expected on", " · ".join(link(x) for x in sorted(di, key=str))))
        if rng: rows.append(("range", " · ".join(link(x) for x in rng)))
        if ri:  rows.append(("expected to point at", " · ".join(link(x) for x in sorted(ri, key=str))))
        if sc:  rows.append(("subclass of", " · ".join(link(x) for x in sc)))
        if sp:  rows.append(("subproperty of", " · ".join(link(x) for x in sp)))
        if cm:  rows.append(("closeMatch", " · ".join(link(x) for x in cm)))
        if sa:  rows.append(("seeAlso", " · ".join(link(x) for x in sa)))
        if gr:  rows.append(("grounded in", html.escape(gr)))
        if st:  rows.append(("canonical store", html.escape(st)))
        badge = (f'<span class="layer" style="--h:{LAYER_HUE[layer]}">{layer}</span>'
                 if layer in LAYER_HUE else "")
        if val(term, TERM_STATUS) in ("extension", "draft"):
            badge += f' <span class="status">{val(term, TERM_STATUS)}</span>'
        if str(g.value(term, OWL.deprecated)).lower() == "true":
            badge += ' <span class="status dep">deprecated</span>'
        dl = "".join(f'<div class="row"><dt>{k}</dt><dd>{v}</dd></div>' for k, v in rows)
        mod = origin.get(term, "").replace(".ttl", "")
        return f'''<section id="{local(term)}" class="term">
  <h3>{html.escape(lbl)} {badge}<span class="mod">{html.escape(mod)}</span></h3>
  <code class="iri">{html.escape(qname(term))}</code>
  <p>{html.escape(desc)}</p>
  {f'<dl>{dl}</dl>' if dl else ''}
</section>'''

    def grp(pred_type, title):
        terms = sorted((s for s in set(g.subjects(RDF.type, pred_type))
                        if str(s).startswith(NS)), key=local)
        if not terms:
            return ""
        body = "\n".join(render(t) for t in terms)
        return f'<h2 id="{title.lower().replace(" ", "-")}">{title} <span class="n">{len(terms)}</span></h2>\n{body}'

    classes = grp(OWL.Class, "Classes")
    objprops = grp(OWL.ObjectProperty, "Object properties")
    dataprops = grp(OWL.DatatypeProperty, "Datatype properties")
    annprops = grp(OWL.AnnotationProperty, "Annotation properties")
    # individuals: typed by an xeo class, not themselves a class/property
    typed = {s for s in set(g.subjects()) if str(s).startswith(NS)}
    meta = set(g.subjects(RDF.type, OWL.Class)) | set(g.subjects(RDF.type, OWL.ObjectProperty)) \
        | set(g.subjects(RDF.type, OWL.DatatypeProperty)) | set(g.subjects(RDF.type, OWL.AnnotationProperty))
    inds = sorted((s for s in typed if s not in meta
                   and any(str(o).startswith(NS) for o in g.objects(s, RDF.type))), key=local)
    individuals = ""
    if inds:
        body = "\n".join(render(t) for t in inds)
        individuals = f'<h2 id="individuals">Individuals <span class="n">{len(inds)}</span></h2>\n{body}'

    version = val(URIRef(NS), OWL.versionInfo) or ""

    legend = "".join(
        f'<span class="layer" style="--h:{LAYER_HUE[l]}">{l}</span>' for l in LAYERS)

    out = f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>XEO — terms</title>
<meta name="description" content="Term reference for the XEO ontology: classes, properties, and individuals across the core, visibility, analysis, sales, attribution, work and decision modules, and the draft agentic engineering, experiments, company knowledge and design modules.">
<link rel="alternate" type="text/turtle" href="xeo-core.ttl">
<style>
:root {{ color-scheme: light dark; --bg:#f7f5ef; --surface:#fffdf8; --text:#17181c;
  --muted:#5b5f5a; --border:#ddd8c8; --accent:#1f4d4d; --link:#1f4d4d; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#0d0f0d; --surface:#141714;
  --text:#e6e8e1; --muted:#8a9089; --border:#262a24; --accent:#5fd9c0; --link:#5fd9c0; }} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--text);
  font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }}
.wrap {{ max-width:900px; margin:0 auto; padding:2.5rem 1.25rem 6rem; }}
h1,h2,h3 {{ font-family:Charter,"Iowan Old Style",Georgia,serif; line-height:1.2; }}
h1 {{ font-size:2rem; margin:0 0 .25rem; }}
.tag {{ color:var(--muted); font-size:.9rem; }}
h2 {{ margin:3rem 0 1rem; padding-bottom:.35rem; border-bottom:1px solid var(--border);
  font-size:1.4rem; }}
h2 .n, h3 .mod {{ color:var(--muted); font-size:.7em; font-weight:400; }}
.term {{ background:var(--surface); border:1px solid var(--border); border-radius:8px;
  padding:1rem 1.15rem; margin:.9rem 0; scroll-margin-top:1rem; }}
.term h3 {{ margin:0 0 .35rem; font-size:1.12rem; display:flex; align-items:center;
  gap:.5rem; flex-wrap:wrap; }}
.term h3 .mod {{ margin-left:auto; }}
.iri {{ color:var(--muted); font-size:.82rem; }}
.term p {{ margin:.5rem 0 .25rem; }}
dl {{ margin:.5rem 0 0; border-top:1px dashed var(--border); padding-top:.5rem; }}
.row {{ display:flex; gap:.75rem; padding:.15rem 0; }}
.row dt {{ flex:0 0 8.5rem; color:var(--muted); font-size:.85rem; }}
.row dd {{ margin:0; font-size:.9rem; }}
a {{ color:var(--link); text-decoration:none; }}
a:hover {{ text-decoration:underline; }}
a.ext::after {{ content:" ↗"; font-size:.75em; opacity:.6; }}
code {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; }}
.layer {{ font-size:.65rem; text-transform:uppercase; letter-spacing:.04em;
  padding:.1rem .45rem; border-radius:999px; color:#fff; background:var(--h);
  font-family:system-ui; font-weight:600; }}
.status {{ font-size:.65rem; text-transform:uppercase; letter-spacing:.04em;
  padding:.05rem .4rem; border-radius:999px; border:1px solid var(--border);
  color:var(--muted); font-family:system-ui; font-weight:600; }}
.status.dep {{ text-decoration:line-through; }}
.legend {{ display:flex; gap:.4rem; flex-wrap:wrap; margin:1rem 0 0; }}
.lead {{ color:var(--muted); max-width:60ch; }}
.modnote {{ background:var(--surface); border:1px solid var(--border); border-radius:8px;
  padding:.75rem 1rem; margin:1.25rem 0; font-size:.9rem; }}
</style>
</head>
<body>
<div class="wrap">
<h1>XEO — terms</h1>
<p class="tag">Namespace <code>{NS}</code> · prefix <code>xeo:</code> · v{version} ·
<a href="https://github.com/inboundfound/xeo-ontology">repo</a> · CC BY 4.0</p>
<p class="lead">One standards-grounded vocabulary for how engines — search,
generative, answer, conversational — see, cite, and serve content. Every term is
typed by the kind of claim it makes; the strata run from durable bedrock to
interpretive surface:</p>
<div class="legend">{legend}</div>
<p class="tag">A term marked <span class="status">extension</span> is declared and usable but
not something every implementation is expected to support. A term marked
<span class="status">draft</span> belongs to a module still being written and may change or be removed. A term marked
<span class="status dep">deprecated</span> is still valid; its seeAlso names what to write instead.</p>
<div class="modnote">Modules, each needing only core: <code>xeo-core</code> (site, pages, queries, crawls, observations, metrics, website conversions) ·
<code>xeo-visibility</code> (AI answers, prompts, mentions, citations) ·
<code>xeo-analysis</code> (graph algorithms and what they computed) ·
<code>xeo-sales</code> (CRM records and pipeline) ·
<code>xeo-attribution</code> (touches, journeys, revenue, spend, attribution models; <code>xeo-attribution-sales</code> bridges it to sales) ·
<code>xeo-work</code> (clients, contracts, projects, campaigns, objectives, targets; draft: specs, work items, deliverables) ·
<code>xeo-decision</code> (gaps, diagnostics, tactics, recommendations, and the practices that govern them) ·
<code>xeo-agentic</code> (draft: agent harnesses, runtimes, sessions, model and tool calls, enforcement) ·
<code>xeo-experiments</code> (draft: arms, trials, benchmarks, claims and their checks, lessons) ·
<code>xeo-knowledge</code> (draft: company knowledge: meetings, recordings, transcripts, summaries, action items, membership) ·
<code>xeo-design</code> (draft: design systems, tokens, components, patterns, templates, assets; directions, concepts and review decisions) ·
<code>xeo-align</code> (schema.org / PROV-O / SKOS bridges). Machine-readable Turtle:
<a href="xeo-core.ttl">core</a>, <a href="xeo-visibility.ttl">visibility</a>,
<a href="xeo-analysis.ttl">analysis</a>, <a href="xeo-sales.ttl">sales</a>,
<a href="xeo-attribution.ttl">attribution</a>, <a href="xeo-attribution-sales.ttl">attribution-sales</a>,
<a href="xeo-work.ttl">work</a>, <a href="xeo-decision.ttl">decision</a>,
<a href="xeo-agentic.ttl">agentic</a> (draft), <a href="xeo-experiments.ttl">experiments</a> (draft),
<a href="xeo-knowledge.ttl">knowledge</a> (draft), <a href="xeo-design.ttl">design</a> (draft), <a href="xeo-align.ttl">align</a>;
reference values <a href="xeo-schemes.ttl">schemes</a> (<a href="schemes.json">JSON</a>);
vendor mappings <a href="https://github.com/inboundfound/xeo-ontology/tree/main/mappings">mappings/</a>, one file per tool, not part of the ontology;
JSON-LD <a href="context.jsonld">context</a>; Neo4j
<a href="neo4j-profile.json">profile</a> and <a href="context.neo4j.jsonld">context</a>;
SHACL <a href="shapes/xeo-shapes.ttl">shapes</a>.</div>
{classes}
{objprops}
{dataprops}
{annprops}
{individuals}
</div>
</body>
</html>
'''
    return out


def main():
    out = render()
    os.makedirs(os.path.join(HERE, "xeo"), exist_ok=True)
    dest = os.path.join(HERE, "xeo", "index.html")
    with open(dest, "w", encoding="utf-8") as fh:
        fh.write(out)
    n = out.count('class="term"')
    print(f"wrote {dest}  ({n} terms documented)")


if __name__ == "__main__":
    main()
