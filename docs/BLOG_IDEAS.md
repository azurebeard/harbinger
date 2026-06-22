# Blog post ideas — Harbinger v1.x

A curated list of post ideas that promote Harbinger without crossing into marketing. Each is a real technical post — pick the ones that match what you actually have something to say about. Drafts live on [azurebeard.co.uk](https://azurebeard.co.uk); cross-post to the GitHub Discussions tab where appropriate.

---

## 1. "Stop sending everything to Sentinel Analytics: a pre-flight check"

**Suggested title:** *Sentinel's three tiers, and why most operators are paying for the wrong one*

**Executive summary:** Sentinel charges by ingested GB, but it has three tiers (Analytics, Basic, Auxiliary) priced roughly 1× / 1/5 / 1/100. Most operators put everything on Analytics because right-tiering is a manual review job nobody has time for. This post walks through the decision framework, shows what a pre-flight review looks like, and introduces Harbinger as the tool that does the first-pass classification.

**Audience:** Sentinel admins, SOC managers, cost-conscious IT leadership.

**Key takeaway:** A 30-minute Harbinger run on a representative VM gives you a defensible, source-by-source argument for which tier each log type belongs on.

---

## 2. "Running a local LLM on a 4-core VM to classify your logs"

**Suggested title:** *Phi-4-mini on a £40-a-month VM: small models, real work*

**Executive summary:** Demonstrate that meaningful classification work can run on commodity hardware. Benchmark `phi4-mini`, `qwen2.5:1.5b`, and `qwen2.5:3b` on a 4-vCPU CPU-only VM. Show latency distributions, cache hit-rate curves, and the cost of warm vs cold starts. Close with the case for `phi4-mini` as the default in Harbinger.

**Audience:** Engineers evaluating "can we do this without GPUs?"; cost-conscious teams; AI-curious sysadmins.

**Key takeaway:** Real classification at 100+ events/s sustained on hardware that costs less than a coffee subscription, with the cache doing most of the work.

---

## 3. "Observe-only by design: why my log tool refuses to filter your traffic"

**Suggested title:** *Why Harbinger doesn't, and won't, modify your Sentinel feed*

**Executive summary:** Walk through the design decision to keep Harbinger purely observe-only. Cover the blast-radius reasoning, the trust argument (operators should never wonder whether a profiler ate a critical event), and the composability argument (rsyslog already does filtering well). Show the rsyslog snippet that turns Harbinger's report into actual filtering decisions.

**Audience:** Security architects, SOC leads, observability engineers.

**Key takeaway:** Tool boundaries matter. A profiler that also routes is two products in one repo; that doubles the surface area for marginal benefit.

---

## 4. "Catching the loop: when Ollama, rsyslog, and your log classifier eat each other"

**Suggested title:** *The 70-minute feedback loop that turned 60 events into 1,200*

**Executive summary:** A real failure mode where Ollama's request logs got forwarded through rsyslog to Harbinger, which classified them and asked Ollama, which logged them again. Loop amplification of ~20× within minutes. Explain the diagnosis (heartbeat metrics showing >1k events/s from a "quiet" host), the rsyslog-level fix (`programname` filter), the listener-level defence (`drop_programnames`), and the lessons for anyone running co-resident classifier + collector.

**Audience:** SREs, observability engineers, anyone who's had a runaway log pipeline.

**Key takeaway:** Co-resident classifier + log collector needs explicit loop-break filters. Defence in depth: filter at the collector AND in the consumer.

---

## 5. "Building a stable JSON schema for an LLM-driven tool"

**Suggested title:** *Pinning a JSON Schema when the producer is a probabilistic model*

**Executive summary:** How Harbinger ships a JSON Schema (Draft 2020-12) for its output even though the *content* of the output (log classifications) comes from an LLM. Cover the design of the public surface (deterministic structural shape, enum-constrained categorical fields, free-form `log_type` with a length cap), the schema bump process (`v0.3` → `v0.4` when Windows fields were added), and the round-trip test that catches silent drift.

**Audience:** API designers, OSS maintainers, anyone shipping LLM-produced structured output.

**Key takeaway:** Separate the deterministic shell from the model-driven content. Pin the shell. Document the content. Round-trip-test on every release.

---

## 6. "What does 200 GB of nginx access logs look like to Sentinel?"

**Suggested title:** *A cost breakdown of three weeks of small-estate logs in Sentinel*

**Executive summary:** Take a small, representative estate (one web host, one DC, one firewall, one batch box) and walk through a 24-hour Harbinger report. Show the GB/day numbers, the per-tier cost projections, the noise-source list, and the projected savings. Real numbers, real conclusions, no marketing fluff.

**Audience:** SMB IT decision-makers, MSPs sizing client estates, anyone trying to scope Sentinel before committing.

**Key takeaway:** Specific numbers. The post is the kind of evidence that turns "we should probably tier our logs" into "here's exactly what to tier and what we'll save".

---

## 7. "Windows events into Linux Sentinel pipelines: three paths"

**Suggested title:** *NXLog, Winlogbeat, EVTX replay: getting Windows events into a Linux observability stack*

**Executive summary:** Reference post documenting the three supported paths for Windows events into Harbinger (and by extension into any Linux-centric Sentinel pipeline). NXLog `to_json()`, Winlogbeat ECS format, and offline `.evtx` replay. Show the config snippets, the resulting log_type breakdowns, the trade-offs (latency, fidelity, agent overhead).

**Audience:** Hybrid-estate operators, M365 admins, anyone wiring Defender XDR into a non-Microsoft SIEM frontend.

**Key takeaway:** You don't need WEC/WEF to get Windows events into a syslog-centric pipeline. The agents Microsoft already supports (or third-party equivalents) are enough.

---

## 8. "OSS with a security-review gate: how Harbinger ships a CVE-clean release every time"

**Suggested title:** *pip-audit as a release gate: gating OSS shipments on the CVE list*

**Executive summary:** Walk through the release pipeline: tag push → `actions/setup-python` → `pip install -e .[dev,evtx]` → `pip-audit` (gates) → `pytest -q` (gates) → `gh release create`. Show the two `--ignore-vuln` entries (pip-audit's own transitive deps that aren't Harbinger's) and how the gate forces the maintainer to triage every new CVE rather than ignore them. Compare to projects that release with known CVEs in their dep tree.

**Audience:** OSS maintainers, security-conscious release managers, supply-chain-security-aware developers.

**Key takeaway:** A 10-line workflow yaml turns "we'll patch when we get around to it" into "we patched before we tagged".

---

## 9. "The few-shot prompt as a tuning surface: teaching a small LLM your environment"

**Suggested title:** *Tuning a 1.5B-parameter classifier with twenty examples*

**Executive summary:** Show the few-shot prompt structure Harbinger uses (system prompt → ~7 anchor events → unknown anchor → current event). Walk through adding three new anchors for a SonicWall firewall log pattern. Show the before/after impact on classification accuracy. Argue that for small-domain classification, the prompt itself is the model — and it's editable, version-controllable, and reviewable in a way that fine-tuning isn't.

**Audience:** ML practitioners doing applied work, SOC engineers, anyone considering fine-tuning vs prompting trade-offs.

**Key takeaway:** Don't fine-tune until you've exhausted prompting. For 90 % of small-domain classification, twenty good few-shot examples beat a fine-tune at a fraction of the operational cost.

---

## 10. "Apache 2.0, no telemetry, no cloud path: what a thoughtful OSS security tool looks like in 2026"

**Suggested title:** *Building a security tool you can read end-to-end in an afternoon*

**Executive summary:** Reflective post on the design choices behind Harbinger. ~3500 LoC of Python, no telemetry, no auto-update, no cloud dependency, no commercial tier. Cover the trade-offs (smaller community than a venture-backed equivalent; no support; you have to read the code yourself). Argue that this is the right shape for tools in adjacent-to-security spaces where trust is the primary purchasing criterion.

**Audience:** OSS philosophy, security-tool buyers, infosec community.

**Key takeaway:** Some tools should be small, readable, and boring. The combination is rare and valuable.

---

## How to use this list

Pick **two posts per quarter** that align with what you've recently learned or shipped. Don't try to write all ten.

For each post:

1. Draft on [azurebeard.co.uk](https://azurebeard.co.uk).
2. Link from a GitHub Discussions post in the Harbinger repo so the community finds it.
3. Cross-post to LinkedIn, Twitter/X, and the relevant Reddit communities (r/sysadmin, r/AzureSentinel, r/AzureSecurity) with a one-line summary and the link.
4. Update [`docs/blog-links.md`](#) — a hypothetical future doc — once there are >3 posts to link to from the repo.
