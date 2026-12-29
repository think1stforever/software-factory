# Research Dossier: Agent Orchestration Patterns, Ontologies & Semantic Layers, and Schema.org

**Generated:** 2026-12-18  
**Sources:**
1. Video 1: *7 agent orchestration patterns backed by research* (`https://www.youtube.com/watch?v=IA6tr2Vq-3s`)
2. Video 2: *Ontologies 101: RDF, OWL, SHACL and the semantic layer* (`https://www.youtube.com/watch?v=lbFjTa9NO3A`)
3. `https://schema.org/docs/about.html`, `https://schema.org/docs/schemas.html`, `https://schema.org/docs/datamodel.html`, and core type definitions (`Action`, `SoftwareSourceCode`, `DefinedTerm`, `PropertyValue`, `Role`, `Dataset`).

---

## Part 1: Video 1 — *7 agent orchestration patterns backed by research*

### Metadata
- **Title:** 7 agent orchestration patterns backed by research
- **Channel / Speaker:** CS Dojo (YK) — Senior Developer Relations Engineer at Google
- **URL:** `https://www.youtube.com/watch?v=IA6tr2Vq-3s`
- **Published:** `2026-11-30T06:30:23-08:00`
- **Duration:** `14:26` (866 seconds)
- **Reference link from description:** `https://g.dev/ai/patterns`
- **Chapters:**
  - `00:00` Intro: 7 agent orchestration patterns
  - `00:56` The multi-agent coordination tax
  - `01:44` Pattern 1: Separate builder and verifier
  - `02:32` Pattern 2: Split work into parallel lanes
  - `03:45` Pattern 3: Best of N with automated evals
  - `05:06` Pattern 4: Council of models
  - `06:57` Pattern 5: Team of specialist reviewers
  - `08:42` Flowchart: Choosing the right agent pattern
  - `09:20` Coordinator bottlenecks and middle-manager tax
  - `10:15` Pattern 6: Pass instructions verbatim
  - `11:03` Pattern 7: Super team agent loop
  - `12:13` C++ physics, light, and stereo sound demo
  - `14:04` Open-source plans and wrap-up

### Executive Breakdown & Orchestration Patterns

#### Core Premise: The Multi-Agent Coordination Tax (`00:13`–`01:43`)
- Most developers run multi-agent teams "by vibe" (e.g., team leader + middle managers + role personas).
- **Key finding:** Harder problems do **not** automatically benefit from more agents. Adding agents introduces a **coordination tax** (analogous to Brooks' Law: *"if one developer can solve a problem in one month, two developers will solve the same problem in two months"*).
- Too many middle managers or forcing multiple agents onto **sequential** tasks (e.g., building foundation → columns → roof) degrades performance rather than improving it.

#### The 7 Patterns

1. **Pattern 1: Separate Builder and Verifier (`01:44`–`02:31`)**
   - **Topology:** Main thread (Builder) → spawns fresh-context subagent (Verifier).
   - **Why it works:** Asking the same agent that wrote code to verify it carries confirmation bias and polluted context. A separate agent with **fresh context** catches more defects.
   - **Use case:** Medium-complexity tasks where correctness matters.

2. **Pattern 2: Split Work into Parallel Lanes (`02:32`–`03:44`)**
   - **Topology:** Main thread decomposes into cleanly separable lanes (e.g., `frontend`, `backend`, `docs`, distinct folders) → parallel workers → main thread merges.
   - **Boundary condition:** Effective **only** when subtasks are genuinely independent. Sequential/coupled tasks backfire under parallelization.

3. **Pattern 3: Best of N with Automated Evals (`03:45`–`05:05`)**
   - **Topology:** Main thread spawns $N$ parallel workers in isolated workspaces (e.g., separate git worktrees) exploring different solution spaces → deterministic tests/evals score all $N$ → keep the winning solution.
   - **Why it works:** Replaces sequential "try, revert, try again" with parallel exploration. Most effective when an objective automated oracle exists (unit tests, benchmarks, chess-engine-style matches); still helps without automated checks, though less strongly.

4. **Pattern 4: Council of Models (`05:06`–`06:56`)**
   - **Topology:** Multiple models—ideally from **different model families/providers** (e.g., Gemini, Claude Opus, OpenAI)—independently propose designs/solutions → blind peer voting (judges do not know which model authored which proposal) → synthesize strongest elements or pick the winner, optionally iterating in rounds.
   - **Why it works:** Cross-family diversity complements individual model blind spots. Especially strong for **subjective/architectural/design** problems (e.g., logo design, system architecture) where deterministic automated tests do not exist.

5. **Pattern 5: Team of Specialist Reviewers (`06:57`–`08:41`)**
   - **Topology:** Main thread fans out to multiple read-only reviewers, each scoped to **one specific concern** (e.g., UX, code simplicity, edge cases, security) → reports aggregated back to main thread.
   - **Research backing:** Grounded in a classic **1995 human code-review study** (reviewers find more bugs when assigned a specific focus area) and replicated in newer studies with **AI judges**.

6. **Pattern 6: Pass Instructions Verbatim (`09:20`–`11:02`)**
   - **Failure mode addressed (Middle-Manager Tax):** When a human delegates to a coordinator/manager thread and the manager paraphrases instructions to worker subagents, critical intent and nuance are lost.
   - **Solution:** The coordinator must quote the user's original prompt/requirements (or voice notes) **verbatim** when dispatching to workers, rather than summarizing or rewriting them.

7. **Pattern 7: Super Team Agent Loop (`11:03`–`12:12`)**
   - **Topology (Composite Pipeline):**
     1. **Design phase:** Council of Models (architecture/design before coding).
     2. **Implementation phase:** Builder + fresh-context Verifier (and parallel lanes / Best of N where appropriate).
     3. **Review phase:** Team of Specialist Reviewers → iterate fixes for a couple of rounds until solid.
   - **Caveat:** Each individual block is research-backed; the full end-to-end composition is empirically validated by practice rather than a single unified paper.

#### Pattern Selection Heuristic (`08:42`–`09:19`)
- **Simple task:** Single thread (zero orchestration overhead).
- **Medium task:** Builder + Verifier.
- **Cleanly separable components:** Parallel Lanes.
- **Hard problem with deterministic evals:** Best of N (isolated worktrees).
- **Ambiguous/subjective design:** Council of Models (blind cross-family voting).
- **High-stakes quality gate:** Team of Specialist Reviewers.

#### Demo Proof Point (`12:13`–`14:03`)
- Built a zero-dependency C++ physics, lighting, and **real-time simulated sound-wave** library from scratch in ~1 week (~6 billion tokens, ~80,000 LOC) using these orchestration patterns with frontier models.

### Key Verbatim Quotes (Video 1)
- `[00:16]` *"a lot of developers, including some of you, probably run teams of agents or agent orchestration by vibe."*
- `[00:45]` *"to solve a harder problem, should you always use more agents? The answer there is it turns out no."*
- `[01:13]` *"if one developer is able to solve a problem or build a project in one month, two developers will be able to solve the same problem in two months."*
- `[02:01]` *"it turns out it performs better if you ask a separate agent with fresh context, a verifier, to verify the results."*
- `[03:13]` *"if it's more of a sequential task... then if you have too many agents, that could actually backfire."*
- `[05:12]` *"you have multiple models, ideally models from different families come up with different solutions... and then have them vote on each other's ideas without telling them which model came up with which idea."*
- `[07:26]` *"they were able to find more mistakes when they asked them to kind of specialize in one particular area. And it turned out the same type of results... were able to find for AI judges as well."*
- `[09:56]` *"the middle manager problem where... the manager thread will give it to one of the workers, but it might not be able to represent what you were trying to solve... there's actually a simple solution to that, and that is to have it pass your instruction verbatim."*

---

## Part 2: Video 2 — *Ontologies 101: RDF, OWL, SHACL and the semantic layer*

### Metadata
- **Title:** Ontologies 101: RDF, OWL, SHACL and the semantic layer
- **Channel / Speaker:** Martin Ristov (with featured guests **R.V. Guha**, co-founder of `schema.org` and co-editor of W3C RDF Schema; and **Steve Ash**, Senior Principal Engineer, AWS Context)
- **URL:** `https://www.youtube.com/watch?v=lbFjTa9NO3A`
- **Published:** `2026-11-26T10:32:39-08:00`
- **Duration:** `39:10` (2350 seconds)
- **Chapters:**
  - `00:00` Agents are everywhere
  - `01:24` When agents guess
  - `03:49` Where agents came from
  - `06:45` Machines that guess
  - `08:40` Aristotle's big question
  - `10:38` The stories meet
  - `12:31` The web learns meaning
  - `14:14` What's inside an ontology
  - `16:08` How to build one
  - `17:27` Reuse: schema.org, FIBO, SNOMED
  - `19:53` RDF: triples and IRIs
  - `21:54` RDFS: classes and inference
  - `25:06` OWL: richer rules
  - `27:14` OWL's surprise: sameAs
  - `28:06` SHACL: checking the data
  - `30:17` Recap: the four layers
  - `31:00` Neurosymbolic AI, step by step
  - `34:44` The semantic layer
  - `37:31` Can agents explain themselves?

### Executive Breakdown & Ontology Principles

#### 1. Why Agents Fail Without Ontology: The "Meaning Gap" (`01:20`–`03:48`)
- Survey cited: most business leaders expect agents to transform their business, but only ~1 in 8 say their data is ready.
- **Concrete failure example (Jacket Return):** Policy says *"30 days"*. Order has three dates: `ordered`, `shipped`, `delivered`. Worse, *"delivered"* means "left warehouse" to the warehouse system and "arrived at doorstep" to the courier system.
- Because nobody wrote down the meaning in machine-usable form, the LLM probabilistically guesses `ordered` date (35 days ago → wrong rejection) instead of courier `delivered` date (25 days ago → 5 days remaining).
- **Steve Ash (AWS):** Terms like `revenue` mean completely different things depending on who is asking; without organizational context/ontology, the model picks *something* and is **confidently wrong without provenance**.
- **Core thesis:** The problem usually isn't the model—it's **unwritten meaning**.

#### 2. Two Historical Threads Converging into Neurosymbolic AI (`03:49`–`14:13`)
- **Thread A (AI / Agents):** 1955 Dartmouth proposal → Selfridge's *Pandemonium* → Shakey the Robot (*perceive → decide → act*) → 1980s Expert Systems & Cyc (R.V. Guha: *"in order to be smart, a computer needs to know a lot about the domain"*) → AI Winter (brittle handwritten rules) → ML / Transformers / LLMs (flexible, probabilistic next-token predictors that *guess*).
- **Thread B (Ontologies):** Aristotle (*"What kinds of things are there?"*) → Porphyry's Tree (genus + differentia: `substance → body → living → animal → human`) → Carl Linnaeus (hierarchical taxonomy + shared two-part canonical names) → Quillian's Semantic Networks (1960s: store `can fly` once on `Bird`, inherit to `Canary`) → Tom Gruber (1993) + Studer, Benjamins & Fensel (1998):
  - **Definition:** *"An ontology is a **formal, explicit specification of a shared conceptualization**."*
    - **Conceptualization:** View of the world (kinds of things + connections).
    - **Explicit:** Written down, not in people's heads.
    - **Specification:** Precise enough that people/machines don't guess.
    - **Formal:** Machine-readable and machine-reasoned.
    - **Shared:** Agreed across teams/systems (if one team owns it alone, it doesn't scale).
  - → Tim Berners-Lee's Semantic Web & MCF→RDF (R.V. Guha & Tim Bray) → Google Knowledge Graph (*"things, not strings"*).

#### 3. Anatomy of an Ontology & Why Graph > Fixed Tables (`14:14`–`16:07`)
- **Core primitives:**
  - **Classes** (kinds of things: `Customer`, `Order`, `Product`).
  - **Properties:** Both **relationships** (`places`, `contains`) and **attributes/details** (`price`, `size`, `deliveredOn`).
  - **Instances:** Real records (`Maria`, `Order 42`, `Winter Bundle`) → Ontology + Instances = **Knowledge Graph**.
  - **Mappings:** Connect ontology concepts to underlying physical storage (tables/columns/APIs).
- **Why Graph over rigid relational tables:** Adding a new concept (e.g., `GiftCard` bought by `Customer`, applied to `Order`) in a relational schema forces migrations, query rewrites, app retesting, and cross-team alignment. In a graph, you add the node/class and link it to existing classes without breaking existing consumers.

#### 4. How to Build & Reuse (`16:08`–`19:52`)
- **Start with competency questions:** *"If your ontology can't help answer your real questions, it's just a nice drawing."*
- **Hybrid methodology:**
  - **Top-down:** Domain experts define concepts, boundaries, and business rules.
  - **Bottom-up:** Inspect existing data/logs/support chats (LLMs can do a fast first-pass extraction of candidate classes/relations, then humans validate).
  - **Meet in the middle** and **reuse existing vocabularies** (`schema.org`, `FIBO` in finance, `SNOMED CT` in healthcare, `GS1` in retail).
- **R.V. Guha's insight on why `schema.org` succeeded (`17:51`–`18:30`):** Earlier shared vocabularies failed because they lacked an immediate incentive loop. `schema.org` tied structured markup directly to **Rich Snippets** → higher click-through rates → immediate ROI for publishers.
- **Pragmatic reuse rule:** `schema.org` gives you shared *vocabulary* (e.g., `merchantReturnDays`), **not** your internal business rules (e.g., that `Jacket` is `Clothing` and inherits the 30-day policy). Borrow what fits; layer your own rules on top.

#### 5. The W3C Semantic Stack, Layer by Layer (`19:53`–`30:59`)
1. **RDF (Resource Description Framework):**
   - Everything is a **triple**: `(subject, predicate, object)` (or literal value).
   - Every entity and relationship gets an **IRI** (global web-address-style identifier) so order, shipping, and support systems point to the exact same `Order 42`.
   - Queryable via **SPARQL**.
2. **RDFS (RDF Schema):**
   - Adds `Class`, `subClassOf` (Porphyry's tree inheritance), and `domain` / `range` on properties.
   - Enables a **Reasoner** to perform **inference** (e.g., `Jacket ⊑ Outerwear ⊑ Clothing` + policy on `Clothing` → applies to `Jacket`).
   - **Limitation:** RDFS *trusts* input blindly and never validates. If messy data says `Order 45 placedBy GiftCard`, RDFS infers `GiftCard` is a `Customer`!
   - *Guha's simplicity maxim (`24:21`):* *"You can come up with something complicated if you want a thousand people to use it. If you want a million people to use it, it needs to be really simple."*
3. **OWL (Web Ontology Language):**
   - Fills 4 critical expressive gaps RDFS cannot model:
     1. **Disjoint classes** (`Jacket` and `Shoes` never overlap → contradiction if both).
     2. **Inverse properties** (`Maria places Order 42` ↔ `Order 42 placedBy Maria`).
     3. **Transitive properties** (`Order contains Bundle` + `Bundle contains Jacket` → `Order contains Jacket`).
     4. **Functional properties** (`placedBy` has at most 1 `Customer` per `Order`).
   - **The OWL `sameAs` Surprise (`27:14`–`28:05`):**
     - OWL makes **no Unique Name Assumption** and uses the **Open World Assumption (OWA)**.
     - If `Order 42` has `placedBy Maria` and `placedBy Sam` (and `placedBy` is functional), OWL does **not** throw an error—it infers `Maria owl:sameAs Sam`, potentially leaking Maria's order to Sam! If an order has *no* customer, OWL assumes one exists somewhere unmentioned.
4. **SHACL (Shapes Constraint Language):**
   - Solves data quality via **Closed World Validation** (checks stored data as-is against declared *Shapes*).
   - Catches: 2 customers on `Order 42`, 0 customers on an order, `"last Tuesday"` instead of an `xsd:date`, or a `GiftCard` code not in the `Customer` list.
   - Outputs structured **validation reports** (record, property, value, violated rule) that humans or agents can remediate.
- **Why you need BOTH OWL and SHACL:** OWL = Open-World **Inference** (derives new facts). SHACL = Closed-World **Validation** (enforces data integrity).

#### 6. Neurosymbolic Execution & The Semantic Layer (`31:00`–`38:43`)
- **5-Step Grounded Tool-Call Loop (`32:06`–`34:43`):**
  1. **Question (Neural):** User asks *"this jacket fits like a sleeping bag, can I just return the jacket?"* LLM parses messy natural language.
  2. **Tool Call (Symbolic vocabulary):** Agent calls a tool speaking ontology terms (`returnWindow(jacket, order=42)`), not raw table/column codes.
  3. **Ontology Reasoning:** Reasoner resolves `Order 42 → Bundle → Jacket ⊑ Clothing → 30 days from delivery`.
  4. **Mappings:** Translate `delivered` to the courier doorstep timestamp column in the shipping DB → `25 days ago`.
  5. **Auditable Answer:** `5 days remaining`, **with a deterministic provenance chain** (which rule, which query, which table, which timestamp).
  - *"Probabilistic reasoning on the inside and logical guardrails on the outside."*
- **Why RAG / Vectors / Markdown Skills Alone Fail at Enterprise Scale (`35:50`–`37:30`):**
  - For 1 agent and 1 question, a DB view or markdown skill file is fine.
  - At enterprise scale (many teams, many agents, multiple conflicting meanings of `delivered` or `revenue`, regulatory/accounting definitions where misuse can violate law), every agent otherwise makes its own independent best-effort guess.
  - A **Semantic Layer** (ontology + mappings) writes meaning down **once** as machine-checkable data. Change the return policy once → every agent updates automatically.
  - **Emil Eifrem (Neo4j) principle:** *"Thinner agents on a smarter, shared substrate."*

### Key Verbatim Quotes (Video 2)
- `[02:41]` *"the model isn't really the problem here. The problem is meaning. Nobody wrote down what 30 days counts from. Not in a way a machine can use."*
- `[03:35]` *"This is where neurosymbolic AI comes in. You pair the guesser with something that knows, an ontology."*
- `[06:29]` *"the fundamental hypothesis, and it's still true, is that in order to be smart, a computer needs to know a lot about the domain."* (R.V. Guha)
- `[11:42]` *"An ontology is an explicit specification of a conceptualization."* (Tom Gruber) — plus *"Formal and shared."*
- `[14:20]` *"I think today a lot of people get it wrong and think that ontologies are only for ontologists... I think ontologies are for everybody who is trying to describe information and knowledge."* (R.V. Guha)
- `[24:21]` *"you can come up with something complicated if you want a thousand people to use it. If you want a million people to use it, it needs to be really simple."* (R.V. Guha)
- `[29:27]` *"OWL does inference... and it assumes an open world... SHACL, on the other hand, does validation... and it assumes a closed world."*
- `[34:20]` *"this is not the model explaining its thinking, but a cited, explainable, and auditable answer."*
- `[34:38]` *"Probabilistic reasoning on the inside and logical guardrails on the outside."*
- `[37:27]` *"Thin agents on a smarter, shared substrate."* (quoting Emil Eifrem)

---

## Part 3: Deep Structural Breakdown of `schema.org`

### 1. Mission, Governance & Scale (`about.html`, `schemas.html`)
- **Origin:** Founded in 2011 by Google, Microsoft, Yahoo, and Yandex; led by **R.V. Guha** (Steering Group chair) and **Dan Brickley** (Community Group chair / webmaster).
- **Governance:** Two-tier model via W3C Schema.org Community Group (GitHub `schemaorg/schemaorg`, `[REDACTED_EMAIL]`) + Steering Group approval for releases.
- **Scale (`schemas.html`):** **826 Types**, **1,540 Properties**, **19 Datatypes**, **96 Enumerations**, and **544 Enumeration members**.
- **Extensions architecture:**
  - *Hosted sections* (`auto`, `bib`, `health-lifesci`, `meta`, `pending`, `attic`) — all live in one unified namespace; `pending` is the staging area for unratified terms.
  - *External extensions* — independent vocabularies built on the same data model (e.g., **GS1 Web Vocabulary**, **Croissant** for ML datasets).

### 2. Data Model (`datamodel.html`)
- **Lineage:** Derived from **RDF Schema (RDFS)** (which itself drew from **CycL** and **MCF**). Canonical machine representation is **RDF/Turtle** (plus JSON-LD, Microdata, RDFa).
- **Multiple Inheritance:** Types form a **multiple-inheritance hierarchy** under `Thing` (a type can be a `subClassOf` multiple parent types, and an entity can simultaneously carry properties from independent types like `Book` and `Product`).
- **Pragmatic `domainIncludes` / `rangeIncludes`:**
  - Unlike strict RDFS `rdfs:domain` / `rdfs:range` (which force artificial union types or trigger unwanted inferences), `schema.org` uses **`domainIncludes`** and **`rangeIncludes`**.
  - A property can list multiple expected domain types and multiple expected range types—intended as **advisory guidelines**, not rigid logical axioms.
- **Reflective Meta-model:** Uses `Class`, `Property`, `domainIncludes`, `rangeIncludes` so the schema describes itself.
- **Collections & Multiplicity:**
  - Every property is multi-valued by default (JSON-LD array) and treated as an unordered set unless wrapped in `@list` (`rdf:List`), `rdf:Seq`, `rdf:Bag`, or `rdf:Alt`.
  - When wrapped in a collection, the property's `rangeIncludes` applies to the **elements**, not the container.
- **Pragmatic Conformance (Postel's Law):**
  - *"Some data is better than none."* Publishers frequently pass `Text` where `Person`/`Organization`/`Thing` is expected, or mix types freely.
  - Validators warn on ambiguity rather than treating unexpected extensions as hard errors.
- **Identity & Disambiguation Primitives:**
  - `@id` (JSON-LD) / `itemid` / `resource` for canonical URIs.
  - `identifier` (with `PropertyValue` for typed non-URI IDs like DOIs, SKUs, GTINs).
  - `sameAs` (links to authoritative external identity pages), `url` (official page), `mainEntityOfPage` / `mainEntity` (primary topic of a page), `about` (topics covered).

### 3. Core Hierarchy & Key Types for Agentic / Engineering Systems
Under `Thing`:
- **`Action`** (`potentialAction`, `actionStatus`, `agent`, `participant`, `object`, `instrument`, `result`, `actionProcess` → `HowTo`, `startTime`, `endTime`, `location`, `error`):
  - Models both **performed actions** (`CompletedActionStatus`, `FailedActionStatus`, `ActiveActionStatus`) and **affordances** (`PotentialActionStatus` via `potentialAction`, `target` → `EntryPoint`).
- **`CreativeWork`** → **`SoftwareSourceCode`** (`codeRepository`, `codeSampleType`, `programmingLanguage`, `runtimePlatform`, `targetProduct`), **`SoftwareApplication`**, **`Dataset`** (`distribution`, `includedInDataCatalog`, `variableMeasured`, `measurementTechnique`), **`HowTo`** (`HowToStep`).
- **`Organization`**, **`Person`**, **`Event`**, **`Place`**.
- **`Intangible`**:
  - **`DefinedTerm`** & **`DefinedTermSet`** (`termCode`, `inDefinedTermSet`) — lightweight controlled vocabularies / taxonomies without heavy OWL machinery.
  - **`PropertyValue`** (`propertyID`, `value`, `unitCode`, `unitText`, `minValue`, `maxValue`, `valueReference`) — extensible key-value-unit attributes.
  - **`Role`** (`roleName`, `startDate`, `endDate`) — reifies n-ary relationships (e.g., *who* held *what role* on *what entity* during *which dates*) without inventing dozens of specialized sub-properties.

### 4. JSON-LD Pattern
```json
{
  "@context": "https://schema.org",
  "@type": ["CreativeWork", "SoftwareSourceCode"],
  "@id": "https://example.org/repos/orders-service",
  "name": "Orders Service",
  "programmingLanguage": "Python",
  "potentialAction": {
    "@type": "Action",
    "name": "ValidateReturnEligibility",
    "actionStatus": "https://schema.org/PotentialActionStatus",
    "object": { "@type": "Order" },
    "result": { "@type": "PropertyValue", "propertyID": "daysRemaining" }
  }
}
```

### 5. What `schema.org` Is GOOD At vs. Where Operational Ontologies Must Complement It

| Dimension | What `schema.org` Does Well | Where Custom / Operational Ontologies (e.g., OWL/SHACL or Palantir-style Object/Link/Action) Must Complement It |
| :--- | :--- | :--- |
| **Scope & Reuse** | Broad, universally recognized vocabulary (`Person`, `Organization`, `Product`, `Order`, `Dataset`, `SoftwareSourceCode`, `Action`, `DefinedTerm`) with zero-friction JSON-LD interoperability. | Explicitly **not a universal ontology** (`datamodel.html`). Lacks domain-specific internal concepts (e.g., company-specific `ReturnWindowPolicy`, `WarehouseHandoff`, `RiskTier`). |
| **Semantics & Inference** | Lightweight taxonomy (`subClassOf`) and advisory `domainIncludes`/`rangeIncludes`. Easy for humans and LLMs to emit. | Does **not** express formal axioms: no disjointness, no transitivity, no inverse properties, no cardinality/functional constraints, no business rules (e.g., `Order → Bundle → Jacket` inherits `Clothing` policy). |
| **Data Validation** | Permissive by design (Postel's Law: accepts `Text` for `Person`). | Cannot enforce strict enterprise data contracts; requires **SHACL** (or typed operational schemas) for closed-world validation before agents act. |
| **Kinetic / Operational Actions** | `Action` + `potentialAction` + `EntryPoint` describe *web affordances* and *audit records* (`agent`, `object`, `instrument`, `result`, `error`). | Does not define **preconditions, side-effect guarantees, transactional state transitions, RBAC/permissions, or deterministic writeback mappings** to live operational systems—those belong in an operational action layer. |
| **Design Philosophy** | **"Borrow what fits, extend cleanly without boiling the ocean"** — reuse `schema.org` IRIs for shared nouns/verbs, use `DefinedTerm` / `PropertyValue` / `Role` for light extension, and layer custom namespace terms + formal rules only where precision is required. | Must own the **formal rules, mappings to physical tables/APIs, and closed-world constraints** so agents get deterministic, auditable answers rather than guesses. |
