# Sources & References

Software Factory v3.3 builds on publicly available talks, research papers, engineering blogs, open-source frameworks, and semantic web standards.

## YouTube Videos

| # | Title | Channel / Speaker | Length | What We Took From It |
| :-: | :--- | :--- | :-: | :--- |
| 1 | [All Code Is Slop (Except Mine)](https://www.youtube.com/watch?v=O_zcc6Xl12g) | AI Engineer · Lauren Tan (`@poteto`) | 17:31 | Scaling agent PR volume with low revert rates via feedback loops and structural constraints |
| 2 | [BMAD vs. GSD: Which Is Better for Agentic Coding?](https://www.youtube.com/watch?v=-Mip_TAht3M) | IBM Technology · Sam Anthony | 09:08 | Hybrid routing: `BMAD` upfront specs/DoD for ambiguous epics, `GSD` zero-overhead execution for clear tasks |
| 3 | [Software factories, the future of engineering, and mindset with Lauren Tan](https://www.youtube.com/watch?v=7_kbBlaCQ9k) | Matt Palmer & Lauren Tan (`@poteto`) | 1:32:41 | Software factories, Poteto pyramid, taste, and moving repeated corrections out of chat into tooling |
| 4 | [7 agent orchestration patterns backed by research](https://www.youtube.com/watch?v=IA6tr2Vq-3s) | CS Dojo (YK) | 14:26 | Multi-agent coordination tax, separate builder/verifier, parallel lanes, Best-of-N, model councils, specialist reviewers, verbatim instruction dispatch ([citations](https://g.dev/ai/patterns)) |
| 5 | [Ontologies 101: RDF, OWL, SHACL and the semantic layer](https://www.youtube.com/watch?v=lbFjTa9NO3A) | Martin Ristov (with R.V. Guha & Steve Ash) | 39:10 | Explicit machine-checkable meaning, RDF/RDFS/OWL vs. closed-world SHACL validation, neurosymbolic grounding |
| 6 | [Poteto's Secret to Quality AI Code — Syntax #1064](https://www.youtube.com/watch?v=oUxt3qG3QvE) | Syntax Podcast · Lauren Tan (`@poteto`) | 28:46 | *"Stop writing markdown for your AI"* — 4-tier promotion hierarchy (architecture/types → lints → tests → prose last) ([episode page](https://syntax.fm/1064)) |
| 7 | [Poteto (creator of pstack) on shipping 1,000s of PRs a month](https://www.youtube.com/watch?v=MN9dGgmLyso) | Original upload ([EN/TW mirror](https://www.youtube.com/watch?v=J69sqk8K5ek)) | 1:05:36 | Restrictive lints, trust ladder, and "only one way to do something" (Dune Structural Impossibility) |
| 8 | [Dynamic subagents and reliable parallel-agent workflows](https://www.youtube.com/watch?v=5AkdMangfNk) | LangChain · Colin Francis | 25:54 | Moving orchestration loops and aggregation into code while isolating subagent context |

## Research Papers

- **Recursive Language Models (RLMs)** — [arXiv:2512.24601](https://arxiv.org/abs/2512.24601) · Treating long contexts as external programmatic variables rather than dumping them into the prompt window (basis for `sf-gates rlm-exec`).
- **Oolong: Evaluating Long Context Reasoning and Aggregation** — [arXiv:2511.02817](https://arxiv.org/abs/2511.02817) · Evidence that single-pass frontier aggregation degrades badly at long context; slice → analyze → aggregate in code.
- **MARS: Modular Agent with Reflective Search** — [arXiv:2602.02660](https://arxiv.org/abs/2602.02660) · Separating hypothesis search lineage from task DAG execution.
- **Towards Execution-Grounded Automated AI Research** — [arXiv:2601.14525](https://arxiv.org/abs/2601.14525) · Separating patch, execution, evaluation, and governance states.

## Engineering Blogs & Open-Source Frameworks

- **Anthropic — Effective Context Engineering for AI Agents** — https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
- **Claude Code — Dynamic Workflows** — https://claude.com/blog/introducing-dynamic-workflows-in-claude-code
- **LangChain Deep Agents** — [repo](https://github.com/langchain-ai/deepagents) · [dynamic subagents blog](https://www.langchain.com/blog/introducing-dynamic-subagents-in-deep-agents) · [how to use RLMs in Deep Agents](https://www.langchain.com/blog/how-to-use-rlms-in-deep-agents) · [docs](https://docs.langchain.com/oss/python/deepagents/dynamic-subagents)
- **Alex Zhang — Recursive Language Models Blog** — https://alexzhang13.github.io/blog/2025/rlm/
- **OpenAI / Lopopolo — Harness Engineering** — https://github.com/lopopolo/harness-engineering (CC BY 4.0)
- **Recursive Coding Agents (`rawwerks`)** — [repo](https://github.com/rawwerks/recursive-coding-agents) · [RLM rubric](https://github.com/rawwerks/recursive-coding-agents/blob/main/rlm-rubric/rlm-rubric.md) · [`ypi`](https://github.com/rawwerks/ypi)
- **Cerebras — How We Built Our Knowledge Base** — https://www.cerebras.ai/blog/how-we-built-our-knowledge-base
- **Weco AI — AIDE² First Evidence of Recursive Self-Improvement** — https://www.weco.ai/blog/first-evidence-of-recursive-self-improvement
- **Google AI Orchestration Patterns** — https://g.dev/ai/patterns

## Standards & Local Decision Model

- **Schema.org Vocabulary & Data Model** — [about](https://schema.org/docs/about.html) · [datamodel](https://schema.org/docs/datamodel.html) · [schemas](https://schema.org/docs/schemas.html) · Core reused concepts: `Action`, `SoftwareSourceCode`, `DefinedTerm`, `PropertyValue`, `Role`, `Dataset`.
- **Fastino GLiDE-9B (via `llama.cpp` `/v1/systemone`)** — Local single-forward-pass (`output_tokens: 0`) decision model architecture (weights excluded from repo; run locally on loopback only).

## Further Reading in This Repo

- [`docs/WHY_WE_BUILT_IT_THIS_WAY.md`](./docs/WHY_WE_BUILT_IT_THIS_WAY.md)
- [`docs/Software_Factory_v3_3_Local_Decision_Model_Architecture.md`](./docs/Software_Factory_v3_3_Local_Decision_Model_Architecture.md)
- [`docs/Harness_Agnostic_RLM_and_Continual_Learning_Guide.md`](./docs/Harness_Agnostic_RLM_and_Continual_Learning_Guide.md)
- [`docs/research-videos-and-schemaorg-synthesis.md`](./docs/research-videos-and-schemaorg-synthesis.md)
