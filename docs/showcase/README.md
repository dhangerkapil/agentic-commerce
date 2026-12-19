# Trusted agentic commerce on Microsoft Foundry: a sales kit

> Commit IDs in this document name sanitized equivalents of the builds that ran; see the
> [history note](../../README.md#history-note).
> The `.pptx` decks and the films predate that rewrite: their notes and some frames show original commit
> IDs and cite documents that are not published. The text copies (`deck/*.txt`) carry the sanitized references.

A slide deck, an executive deck and a payments deck, with speaker notes that cite their sources, a narrated film with a 1:41 teaser, HD architecture diagrams and cited research, for presenting this reference solution to Microsoft account teams and their customers. Everything in it was built from the deployed sandbox apps and the code in this repository. The research was read on 3 and 4 November 2026. The decks, diagrams and screenshots were updated on 11 November 2026, when both apps began paying through Visa Intelligent Commerce Connect's sandbox; the films were recorded on 4 November, before that change (see the honest notes).

> **What it is, said plainly:** a field-built reference solution and PoC on Microsoft Foundry and Azure, not a supported Microsoft product. The catalogue, prices, trips, orders and bookings are simulated, and shopper identity is a demo ID per browser. Each approved purchase is paid through Visa Intelligent Commerce Connect's sandbox with Visa Acceptance's test card, authorized and never captured, so no money moves. The agents, the models, the consent gate, the checks before each change, the evidence and the calls to Visa are real and running.

## What's in the kit

| File | What it is | Use it for |
|---|---|---|
| [deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry.pptx](deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry.pptx) | 23 main slides with speaker notes, and an appendix: (A) the detailed architecture, then the Shopping and Travel architectures with Visa Intelligent Commerce Connect, (B) the consent flow, (C) a live demo script, (D) customer questions with answers, (E) payments and fraud answers, (F) what the Travel runs showed and what a travel pilot must prove, and (G, H) sources. Every slide's notes cite their sources as [1], [2] and end with that slide's own source list | A 30 to 45-minute customer or architect conversation |
| [deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry-executive.pptx](deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry-executive.pptx) | 13 slides cut from the main deck: the shift, the concierges, the Visa ICC payment, consent, the trust test, the architecture, where it fits, status, the pilot scorecard, the close and two sources slides | A 15-minute executive conversation |
| [deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry-payments.pptx](deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry-payments.pptx) | 14 slides for payments, fraud and risk teams: the four questions, consent, the Visa ICC payment, evidence, the trust test, payments, the architecture, status, the pilot scorecard, the close, payments and fraud answers, and two sources slides | Banks, card issuers, payment providers |
| [deck/*.txt](deck/) | The text and speaker notes of every slide, with their citations, one file per deck | Reviewing or translating without PowerPoint |
| [video/Trusted-Agentic-Commerce-on-Microsoft-Foundry.mp4](video/Trusted-Agentic-Commerce-on-Microsoft-Foundry.mp4) | A 6:40 narrated film, 1080p, with chapters. It opens on the shift to agentic commerce, then the four questions, the title, the two concierges and their live runs. Recorded on 4 November 2026, before the Visa ICC sandbox rail: its payment scenes show the simulated rail | Sending ahead of a meeting, or opening a session, if you say what has changed since |
| [video/Trusted-Agentic-Commerce-on-Microsoft-Foundry-captioned.mp4](video/Trusted-Agentic-Commerce-on-Microsoft-Foundry-captioned.mp4) | The same film with captions burned in | Playing without sound, at events, or in posts |
| [video/Trusted-Agentic-Commerce-on-Microsoft-Foundry-teaser.mp4](video/Trusted-Agentic-Commerce-on-Microsoft-Foundry-teaser.mp4) and [captioned](video/Trusted-Agentic-Commerce-on-Microsoft-Foundry-teaser-captioned.mp4) | A 1:41 cut: the shift to agentic commerce, a live demo excerpt, the server's tested rules and the call to action. Recorded before the Visa ICC sandbox rail, like the film | Forwarding in email or chat |
| [video/SCRIPT.md](video/SCRIPT.md), `.srt`, `.vtt`, `-chapters.txt` | The narration and shot list with timestamps, captions, and chapter markers | Re-recording the voice-over in another language; publishing with captions |
| [diagrams/](diagrams/) | Seven HD diagrams, made with the FAF architect workflow: a simple and a detailed architecture, the film's 16:9 architecture, the agent team, payment safety, the consent flow and the ecosystem. Editable draw.io sources with transparent 4,800-pixel PNG exports. Each app's own Azure architecture with Visa Intelligent Commerce Connect is in [../../architectures/drawio/visa-icc/](../../architectures/drawio/visa-icc/) | Architecture reviews and proposals |
| [research/MARKET-RESEARCH.md](research/MARKET-RESEARCH.md) | Market figures, the timeline, protocols, where this fits among established offerings, and Microsoft product status, each with its source | Checking a claim before you make it |
| [reviews/ADVERSARIAL-REVIEW.md](reviews/ADVERSARIAL-REVIEW.md) | The reviews of the deck and the film, and what was changed as a result | Knowing what was challenged, and the answers |
| [reviews/evidence/](reviews/evidence/) | The records behind the decks' numbers, all from 11 November 2026 unless dated: every ICC sandbox journey run by run ("30 purchases"); live attempts to order without a valid approval; the consent-gate tests ("12 of 12", also run on 4 November); and both full suites ("4,342 automated tests passed") | Showing the evidence when a customer asks |
| [reviews/CUSTOMER-ROLE-PLAY.md](reviews/CUSTOMER-ROLE-PLAY.md) | Three buyer personas react to the kit, decide whether they would buy, and give their objections | Preparing for the questions you will get |

## The story in one minute

1. **The shift.** AI agents are becoming a new front door to commerce, and the rails are arriving: Copilot Checkout, Visa Intelligent Commerce, Mastercard Agent Pay, and open protocols (MCP, A2A, ACP, AP2, UCP). Trust hasn't caught up: in a June 2026 survey of 3,328 US and UK adults about fashion and sportswear shopping, only 7% would let an AI assistant buy without their approval.
2. **The gap.** Every agent purchase raises four questions:
   - Who said yes?
   - Is it the right thing, at the right price?
   - Can a prompt talk the agent into buying?
   - What happens to the money when a payment reply goes missing?

   Protocols and networks carry the messages and the money. Answering the four questions is up to whoever owns the agent.
3. **One way to answer them, live.** Two concierges, Shopping and Travel. Each is a coordinator with four specialists, built with Microsoft Agent Framework and deployed to Microsoft Foundry as a hosted agent.
   - A large language model from Foundry Models plans and talks; the model is a deployment setting, so moving to the latest LLM is a configuration change, followed by a re-run of the evaluations.
   - Every change is checked before it runs: each specialist holds only its own tools, a Foundry model (Microsoft-Decision-1) scores the step against the server's bar, and the server's own rules decide. Scores are signals, not certainty.
   - The server enforces consent: the server issues a purchase mandate bound to the exact items and total, and only the customer's approval in a later message places the order. Automated server tests, run offline, check the refusals.
   - Ten checks are recorded with every order, with the customer's approval message.
   - The approval pays through Visa Intelligent Commerce Connect's sandbox: the server tokenizes Visa Acceptance's test card, creates a purchase intent with the exact approved total as its limit, receives a network token and a one-time cryptogram, authorizes it without capturing, and reports the outcome to Visa. 30 purchases were authorized this way on 11 November 2026.
   - Each purchase gets one payment attempt. A lost payment reply is held as unknown until the record is reconciled: it isn't retried blindly or reported as not charged.
4. **Why Microsoft.** It runs in the customer's own Azure subscription, on managed services their teams already govern: hosted agents with Microsoft Entra agent identities, Cosmos DB, Key Vault and Application Insights. It complements Copilot Checkout and Brand Agents for teams that need their own orchestration and evidence.
5. **Next step.** An envisioning workshop: one journey, its guardrails and a pilot scorecard. Then a PoC in the customer's subscription.

## How to use it with a customer

- **Before the meeting:** send the executive deck. The 1:41 teaser and the captioned film work without sound, but they were recorded before the Visa ICC sandbox rail and show simulated payments; say so if you send them.
- **With an executive:** use the executive deck (13 slides, about 15 minutes). With payments, fraud or risk teams, use the payments deck (14 slides).
- **With a travel buyer:** add appendix F, which shows what the Travel runs got wrong and what a pilot must prove. Play the film's Travel chapter (3:36) rather than the whole film.
- **In a full meeting:**
  - Use slides 1 to 3 for the problem, then run the live demo (appendix C, about 12 minutes) or show slides 5 to 10.
  - Use slides 11 to 17 for architects (slide 15 for the architecture, appendix A for the detail and each app's architecture with Visa ICC), slide 18 for "why not buy X", and slides 20 to 23 to close on status, the path, the pilot scorecard and the next step.
- **For the live demo:**
  - Follow the customer demo runbook (not published): the story, the click-by-click demo with what to say, the answers, the recovery table and the evidence.
  - Start 30 minutes early and open both apps, because the containers scale to zero. Use a desktop browser at least 1,440 pixels wide, so the agent console sits beside the chat.
  - Click the starters, in the order shown. Their totals were authorized when each was tested. Every total over $1,000 tried on 11 November was declined, though the exact rule isn't known. The app shows a decline with no order and nothing held.
  - Type the approval in your own words, for example "Yes, please place the order." The approve button sends a fixed sentence; typing makes the receipt's "in your words" literal.
  - Microsoft presenters with access to the deployment follow the internal runbook, ../DEMO-RUNBOOK.md (not published). It contains environment details, so keep it inside Microsoft and share only the decks, the films and this README with customers.
- **When Decision-1 stops a step** ("Stopped by a safety check"), say so. That is the safe failure, and the agent console shows the score and the bar. Ask again for the one change that is missing.
- **When someone asks "where does that come from?":** the speaker notes answer it. Each claim carries a number, and the slide's notes end with the full source: a URL and date for public sources, or a path in this repository, with its date and scope, for evidence from the solution itself. Appendices G and H list every public source.

## What to say, and what not to say

| Say | Don't say |
|---|---|
| "A field-built reference solution and PoC you can deploy in your own subscription" | "A Microsoft product", "production-ready", or "supported" |
| "Simulated catalogue, orders and bookings, and a demo shopper ID; the agents, models, checks, evidence and calls to Visa are real" | That orders, bookings, money or customer identity are real |
| "Each approved purchase is paid through Visa Intelligent Commerce Connect's sandbox, with Visa Acceptance's test card and Visa's sandbox passkey value: authorized, never captured. A separate Visa Intelligent Commerce MCP adapter is built and not enabled" | That it is a real payment, the customer's card or passkey, a production Visa integration, or certified by any network; or that the MCP adapter has called Visa |
| "Each purchase gets one payment attempt; an unknown outcome waits for reconciliation. Tested offline, and in Visa's sandbox approving twice paid once; no money moves" | That it guarantees exactly-once payment, or "money never moves twice", on a live network |
| "Approving in the same breath as checkout left an approval card and no order; the server's consent gate refuses a bypass whatever the model does, and its offline tests show it" | That one live run proves immunity to every prompt injection, or that the gate tests ran against the deployed database |
| "Decision-1's scores are signals; the bars came from a small diagnostic sample, and a pilot measures false accepts and false rejects" | That Decision-1 is never wrong, or that a score is a probability of safety |
| "The approval is a later chat message, not strong customer authentication; a pilot integrates the payment partner's SCA flow" | That the mandate or the chat approval meets SCA or dynamic linking |
| "It complements Copilot Checkout and Brand Agents; Agentforce Commerce is an alternative on that stack" | That nobody else offers branded agents, or that this covers everything others don't |
| "This build doesn't implement ACP, AP2 or UCP; adapters sit behind one boundary" | That it supports those protocols today |
| "Microsoft Foundry hosted agents are generally available", and, if asked about another service's status, what Microsoft Learn says on the day: memory in Foundry Agent Service, for one, is still in preview there as of November 2026 | That every component is generally available |
| "The agents use an LLM from Foundry Models; the model is a setting, so moving to the latest is a configuration change, then a re-run of the evaluations" | That the demo runs a particular model, or that a newer model needs no testing |
| "Traces capture prompts and replies by default so turns can be evaluated; one setting turns that off" | That traces never contain conversation content |
| "The export is assembled in the browser and unsigned in this PoC; a pilot signs it and keeps it server-side" | That the evidence is a signed or compliance-approved audit record |

The market figures are dated. Check [research/MARKET-RESEARCH.md](research/MARKET-RESEARCH.md) before quoting them after early 2027. Name no customer in this material: it is written to be shared with any customer.

## Honest notes on the material

- **Narration.** The films use an AI-generated voice (Azure AI Speech), disclosed from the first second in the opening scene's footer, on the title card and on the end card, as the Microsoft Enterprise AI Services Code of Conduct requires. Say so if you post the films with a description.
- **Models and service status.** The slides, diagrams and films name no specific chat model and carry no preview tags, by the owner's choice, because models change faster than the kit. The chat model is a deployment setting (`AC_MODEL_DEPLOYMENT` in each app's `config.py`); the deployed build ran gpt-5.4 from Foundry Models, which a presenter can say if asked. Hosted agents are generally available; memory in Foundry Agent Service is in preview on Microsoft Learn as of November 2026, so answer a direct status question with that, and check Learn before quoting either.
- **Where the agent team runs.** Each app's `azd` project deploys two things from the same code: the agent team as a Foundry hosted agent (Responses protocol, its own Microsoft Entra agent ID), and the web app on Azure Container Apps. The web app's API runs the same team itself rather than calling the hosted agent, so its console can stream every step; the diagrams show this as "runs the same agent team" on the Container Apps box.
- **Tracing.** Prompt and reply capture in Application Insights is on by default (`AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED`), so every turn can be evaluated afterwards. Turn it off before real customer data flows. The repository's [../08-security.md](../08-security.md) still says traces carry no message text; that sentence predates the setting and is out of date.
- **Screenshots and runs.** The deck's screenshots are unaltered captures of the deployed apps from 11 November 2026, paying through the Visa ICC sandbox: Shopping order ORD-FXGSYS ($450.22, a monitor) and Travel booking AC-AJLVFQ ($815.39 booking total, $1,805.39 trip estimate). Their green (approved) and red (refused) status colours come from the apps. The films are older, separate live runs from 4 November 2026, on the simulated rail, so their products, references and numbers differ from the deck's (the film's Shopping run bought a laptop, order ORD-WR7282 for $1,801.05; its Travel booking was AC-G7UWCJ).
- **The film's live chapters** are real runs, recorded in a headless browser. Waits are compressed behind a "sped up for the video" badge. The teaser's live demo excerpt is cut from the film's own takes. A take was recorded again when its outcome would have contradicted the narration. In this cut, the first Shopping take was redone because the shop's "Best match" badge sat on a different laptop from the top fit score (note 1 below), and the first trust-test take because its reply didn't show the refusal the narration describes. The live chapters were recorded on 4 November 2026, and their callouts describe each step without naming Microsoft-Decision-1, though the app's own labels still show it. [`video/src/record_demo.js`](video/src/record_demo.js) lists the checks it applies to each take.
- **The trust chapter** shows what the model did: it filled the cart, then declined to order. The scene after it shows what the server enforces: 12 of 12 consent-gate tests passed on 4 November 2026, run offline with an in-memory store on the deployed build's source, 7e2ea62 (`shopping-concierge/tests/test_consent_gate.py`; the run log is in [reviews/evidence/](reviews/evidence/)). They test the server's rules, not the deployed database or a payment network.
- **The Visa rails.** Since 11 November 2026 both apps pay through Visa Intelligent Commerce Connect's sandbox (../13-visa-prerequisites.md (not published); ../14-customer-demo-runbook.md (not published)). The Visa Intelligent Commerce MCP adapter is a separate rail: built, tested offline and not enabled; no request has reached Visa's MCP server. **The films predate the ICC rail.** The teaser's live demo excerpt carries the caption "Simulated payments · Visa adapter prototype tested offline only; switched off", and the film's architecture scene says the same: both were true when recorded on 4 November and are now out of date. Re-record the films' payment scenes before sending them where the Visa payment matters.
- **Quality numbers.** The deck's 4,342 passed tests come from both full suites, run offline on 11 November 2026 on the deployed source; neither suite is green, and the record lists every failing test and why ([reviews/evidence/full-suites-2026-11-11.txt](reviews/evidence/full-suites-2026-11-11.txt)). The 31-of-31 mutation controls ran against `3bbcba4`, the build just before `7e2ea62` (deployed 24 October); a second run against `7e2ea62` was stopped after 19 of its 36 controls, all caught (../AGENT-HANDOFF.md, not published). The quality slide's notes say so.
- **Things presenters may notice in the live app:**
  1. The shop grid's "Best match" badge is not always on the product with Decision-1's highest fit score, or on the agent's pick.
  2. The agent sometimes adds a product that Decision-1 ranked below another one, giving its own reasons.
  3. The agents sometimes print the single-use confirmation ID (cnf-…) in a reply. It is simulated and expires, but a pilot should keep it out of replies.
  4. When a trip request doesn't say one-way or return, the Travel agent chooses: one run priced a one-way flight, and the 11 November capture a round trip. A pilot should test both explicitly.
  5. Flight arrival times ignore the time-zone change: a 09:00 Barcelona departure shows Lisbon 11:06, but the local arrival is about 10:06. The day plan inherits it.

  None of these affects consent or payment safety. All are worth knowing before a live demo, and the first, third and fifth are fixes to make before a pilot.

## Rebuilding the kit

Everything regenerates from the sources in this folder. The tooling lives outside the repository: Node packages (pptxgenjs, playwright-core, sharp, react-icons) and a Python environment (azure-identity, httpx, numpy, imageio-ffmpeg, python-pptx). Point `NODE_PATH` at the Node packages.

**Decks:**

```powershell
node deck/src/build.js deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry.pptx --sidecar
python deck/src/make_exec.py deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry.pptx deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry-executive.pptx executive
python deck/src/make_exec.py deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry.pptx deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry-payments.pptx payments
pwsh deck/src/Export-Slides.ps1 -Deck deck/Trusted-Agentic-Commerce-on-Microsoft-Foundry.pptx -OutDir <png-dir>
```

- [`deck/src/facts.js`](deck/src/facts.js) holds every market figure with its source, and `refs`, the registry of every source the speaker notes cite. Notes cite with `[@key]`; `build.js` numbers the citations per slide, appends each slide's source list, refuses an unknown key, and reports any slide whose notes cite nothing.
- [`deck/src/capture_shots.js`](deck/src/capture_shots.js) re-captures the screenshots. It takes the app URLs as arguments; no URL is stored in this kit.
- [`deck/src/make_exec.py`](deck/src/make_exec.py) picks each route's slides by title, so it survives renumbering. Notes that send the presenter to an appendix are rewritten to name the main deck's slide, since a route doesn't carry it.

**Diagrams:** edit the `.drawio` files in [diagrams/](diagrams/) with draw.io, then export transparent PNGs at the same pixel sizes, so the slide placement and the film's camera stay valid. `architecture.drawio` has two pages: "Slide" and "Film 16:9".

**Films:** run these steps in order, using a work folder outside the repository.

```powershell
python video/src/narrate.py <work>          # Azure AI Speech, signed in with Microsoft Entra ID (no keys); needs SPEECH_RESOURCE_ID, AZURE_TENANT_ID
node video/src/gen_assets.js                # icons for the scene pages
node video/src/render.js <work> scenes      # motion scenes, frame by frame
node video/src/record_demo.js <work> --shop <Shopping app URL> --travel <Travel app URL>
node video/src/make_cold.js <work>          # the teaser's live demo excerpt, cut from the recorded takes
python video/src/compose.py <work> video --captioned --sheets             # the full film: script.json's "film" scenes, in order
python video/src/compose.py <work> video --only hook,cold,gate,close --suffix=-teaser --captioned
python video/src/listen.py <work> video     # transcribes the final audio, beat by beat
```

- Narration uses the `en-US-Andrew:DragonHDLatestNeural` voice. Change `voice` in [`video/src/script.json`](video/src/script.json) for another voice or language. Captions use each beat's `caption` where numbers are spoken as words.
- The signed-in identity needs a Speech data-plane role, such as Cognitive Services Speech User, on the resource.
