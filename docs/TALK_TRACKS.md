# Conference talk tracks — Harbinger v1.x

Five session ideas at varying levels of depth and audience. Each is designed for a real CFP — adapt to the specific conference's format and audience composition.

---

## 1. Lightning talk: "Pre-flight your Sentinel ingestion before you sign the contract"

**Duration:** 10 minutes (CFP-able as 5 or 15 minute slot)
**Audience:** Sentinel admins, IT decision-makers, cost-conscious operators

**Abstract**

> Microsoft Sentinel has three log tiers — Analytics at full price, Basic at a fifth, Auxiliary at a hundredth. Most operators send everything to Analytics because right-tiering is a manual review job. In ten minutes, a live demo of running Harbinger on a real syslog feed, getting a per-source tier recommendation, and showing the projected monthly savings. Live, repeatable, free.

**Learning outcomes**

- Understand the three Sentinel tiers and their pricing.
- Know what an event-by-event tier-recommendation report looks like.
- Have a 30-minute path from "install" to "defensible tier recommendation for my estate".

**Slot fits:** lightning rooms at BSides, conference open spaces, internal show-and-tells, vendor lunch-and-learns.

---

## 2. Practitioner session: "Right-tiering Sentinel without breaking your SOC"

**Duration:** 30 minutes
**Audience:** SOC managers, SIEM engineers, observability leads, MSSPs

**Abstract**

> Sentinel cost reduction is a recurring board ask, but every tier change is a potential blind spot for the SOC. This session walks through a defensible methodology for right-tiering: collect a representative sample, classify per-event with a local LLM, review the recommendations, propose a phased tier change, and measure post-change visibility against pre-change baselines.
>
> We'll cover the practical reality (which logs are *actually* noise, which look like noise but matter when there's an incident), the political reality (how to present "we'd like to move 60 % of your logs to a cheaper tier" without losing the SOC's trust), and the technical reality (what changes when you move a log table from Analytics to Basic and what queries break).
>
> Includes a live demo of Harbinger on a small representative estate.

**Learning outcomes**

1. A repeatable framework for evaluating individual log sources against the three Sentinel tiers.
2. Awareness of which Basic/Auxiliary tier limitations might break existing detections (query semantics, retention, alert rules).
3. A practical workflow: profile → review → propose → phased deploy → measure.
4. The argument template for "we should re-tier" that lands with SOC leads.

**Slot fits:** Microsoft Sentinel community calls, regional security conferences (SteelCon, BSides regional, B-Sides London), Microsoft Ignite community sessions, internal security architecture forums.

---

## 3. Deep-dive: "Building observe-only security tools: trust by construction"

**Duration:** 45 minutes
**Audience:** Security architects, engineering leads, senior infrastructure engineers, OSS authors

**Abstract**

> "Observe-only" sounds like a limitation. In security tooling, it's a feature. This session unpacks what it means to design a tool whose security model is "by construction" — not just "we promise we won't" but "the codebase literally cannot do that".
>
> Using Harbinger as the worked example, we'll walk through five design properties:
>
> 1. Event content stays local (no cloud inference path exists, not just disabled).
> 2. Outbound network is minimal and disable-able (and what "minimal" means in practice).
> 3. Unprivileged by default (and what privileged would have required).
> 4. Bounded resource consumption (queues, caches, retention).
> 5. Hardened systemd deployment (the unit file, line by line).
>
> Then we'll deliberately contrast "observe-only by construction" with "observe-only by configuration" — why the first is much stronger than the second, and what that costs in feature scope.
>
> Finally: how this design choice changes the conversations you have with your security team, your auditors, and your CISO.

**Learning outcomes**

1. A taxonomy of "trust" claims in OSS security tools — from weakest ("we promise") to strongest ("by construction").
2. The five design properties that make a tool observe-only-by-construction.
3. The systemd hardening flag set, with the rationale for each flag.
4. A frame for evaluating other OSS security tools: which trust claims are by construction and which require operator vigilance.

**Slot fits:** BSides (any), FIRST conference, RSA community sessions, Black Hat Arsenal (with a demo extension), CodeBEAM, OSS-summit-style events.

---

## 4. Technical session: "Stable JSON contracts on top of probabilistic producers"

**Duration:** 45 minutes
**Audience:** API designers, OSS maintainers, ML platform engineers, anyone shipping LLM-produced structured output

**Abstract**

> Your tool's output is JSON. The JSON's content comes from an LLM. How do you give downstream consumers a stable contract without restricting the model's freedom to evolve?
>
> Using Harbinger's `profile-v0.4.json` schema as the worked example, this session walks through the design pattern: separate the deterministic structural shell from the model-driven content. Pin the shell with a JSON Schema (Draft 2020-12). Constrain categorical fields to closed enums. Allow free-form content where the model's open-vocabulary nature is the point.
>
> We'll cover:
>
> - The structural decisions (what's a string, what's an enum, what's an open histogram).
> - The version-bump policy ($id changes, breaking vs additive changes, the patch-vs-minor-vs-major decision tree).
> - The round-trip test that catches silent drift (the sample file in the repo + jsonschema validation in CI).
> - The downstream-consumer contract ("ignore unknown fields" must be load-bearing).
> - The pattern for migrating consumers across a breaking change.
>
> Includes the actual schema, the actual CI gate, and a demonstration of what happens when the shape drifts.

**Learning outcomes**

1. A design pattern for stable JSON contracts over LLM output.
2. A schema-versioning policy that's compatible with semantic versioning.
3. A CI pattern that catches structural drift before it ships.
4. A consumer-side migration pattern that doesn't require flag-day cutovers.

**Slot fits:** API conference (API Days, API World), OSS summit, KubeCon adjacent observability tracks, internal architecture forums.

---

## 5. Workshop / hands-on: "Cost-tune your Sentinel ingestion in 90 minutes"

**Duration:** 90 minutes
**Audience:** Sentinel admins (intermediate), with their own laptop and a sample log file

**Abstract**

> Hands-on workshop where attendees stand up Harbinger on a laptop or VM, point it at a sample syslog feed (provided), and produce a real tier-recommendation report for that data. By the end of the workshop you have a JSON report, a Markdown summary, and a clear next-action for your own estate.
>
> Pre-requisites: a Linux VM or laptop with Python 3.11+, Ollama installed, the `phi4-mini` model pulled, and `git`. We'll provide the sample syslog file and a working starter config.
>
> Agenda:
>
> 1. (10 min) Install and smoke-test.
> 2. (15 min) Run against the provided sample feed; render a report; read the JSON.
> 3. (20 min) Tune the classifier: walk through extending the few-shot prompts for a custom log shape.
> 4. (15 min) Tune the confidence floor; observe the effect on the `unknown` bucket.
> 5. (15 min) Configure cost projection for your own region and currency.
> 6. (15 min) Q&A and pair-up on individual environments.
>
> Attendees leave with a working local Harbinger install, a real report, and the muscle memory to run it against their own production-side capture file when they get home.

**Learning outcomes**

1. A working Harbinger install on the attendee's own hardware.
2. Hands-on experience with the four common tuning knobs (model choice, confidence floor, max body chars, few-shot prompt edits).
3. A real per-source tier recommendation report for the workshop's sample data.
4. A clear next-step: capture an hour of your own representative syslog, run the same workflow at home.

**Slot fits:** any conference with a hands-on/workshop track. Particularly: Microsoft Ignite community workshops, regional security conferences with practitioner tracks, BSides workshop rooms, Microsoft user group hack-day sessions.

---

## CFP submission notes

For each talk, the abstract above is the long form. The CFP form usually asks for a shorter version (typically 150–200 words for the public abstract, plus a 50-word version for the schedule). Compress accordingly.

What conferences tend to value:

- **Specific, named tools.** "Harbinger" + "Microsoft Sentinel" beats "AI-powered log classification".
- **A live demo or hands-on element.** Sessions 1, 2, 5 all qualify naturally; sessions 3 and 4 can incorporate a 5-minute live demo segment.
- **Honest trade-offs.** Don't pitch Harbinger as a silver bullet — pitch the design decisions and the trade-offs explicitly. Programme committees pick the second over the first.
- **Operator-side learnings.** "We tried X, this is what broke, this is how we fixed it." Strongest for sessions 2 and 5.

What conferences tend to reject:

- Vendor-pitch-shaped sessions (no matter how technically deep). Harbinger being OSS helps here — there's no commercial product to "sell".
- Talks that don't explain a non-obvious decision. "Here's a tool" is weak; "here's a tool, and here are five decisions that surprised us when we built it" is much stronger.
- Demo-only sessions with no design content. The audience has seen demos before — give them something to think about as well.
