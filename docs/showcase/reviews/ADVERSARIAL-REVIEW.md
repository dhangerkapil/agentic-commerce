# Adversarial reviews of the deck and the film

> Commit IDs in this document name sanitized equivalents of the builds that ran; see the
> [history note](../../../README.md#history-note).

The deck and the film were reviewed before release by separate reviewers: AI review agents briefed to find faults rather than to approve, and an external Codex review that the owner commissioned. They worked separately from the authors and read only. None of this is a third-party audit.

| Reviewer | Brief |
|---|---|
| Claims and confidentiality | Read the deck as a customer architect, a Microsoft marketing lawyer and a competitor would. Find claims that are wrong, unsupported, overstated, inconsistent or confidential. |
| Visual QA | Check every slide render for overflow, clipping, collisions, contrast, crops, typos and inconsistency. |
| Film | Review the film as a customer architect, a legal reviewer and a video producer would, frame by frame, against the script and the sources. |
| External review (Codex) | A market review, a slide review and a film review, each with a skeptical buyer and a payments architect in mind, re-checked every 30 minutes against the exported files. |
| Customer role-play | Three buyer personas (a retail CDO, a travel CTO and a bank's head of payments) decide whether they would buy. See [CUSTOMER-ROLE-PLAY.md](CUSTOMER-ROLE-PLAY.md). |
| The owner | Rejected the first set of diagrams ("I don't like the diagrams in slides... Everything must look great"). |

Each finding was either fixed or answered. The tables below record which, so a presenter knows what was challenged and why the material now reads the way it does.

## 1. Claims and confidentiality (deck): 21 findings

| # | Severity | Finding | What changed |
|---|---|---|---|
| 1 | Blocker | The README pointed customers at an internal runbook that holds environment details. | The README now says the runbook stays inside Microsoft. Only the deck, the film and the README go to customers. |
| 2 | Blocker | "Traces without the conversation's words" is false. Prompt and reply capture is on by default (`AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED`), and the deployment doesn't override it. | Slides 14, 15 and 25 and the README now say traces capture prompts for evaluation by default and that one setting turns this off. The out-of-date sentence in the repository's security doc is flagged in the README. |
| 3 | Blocker | "Microsoft Foundry · Reference solution" on the title slide could read as an official Microsoft reference. | The title slide reads "Field-built PoC · Microsoft Foundry". Its footer says "Field-built reference solution, not a Microsoft product". |
| 4 | Blocker | The ecosystem diagram implied live Copilot, protocol and network connections. | The redesigned diagram uses solid lines only for what this reference connects and dashed lines for pilot work, with a legend. The notes state that ACP, AP2 and UCP are not implemented and that no Mastercard adapter exists. |
| 5 | Blocker | "Enterprise ready" and "Nothing exotic to approve" implied production readiness. | The kicker now reads "Built on managed Azure services". The strip says that security review, sign-in and hardening are pilot work. |
| 6 | Blocker | "Money never moves twice" read as a guarantee, though no real payment has run. | The title now reads "Designed so money never moves twice", with the lede "Tested offline against simulated payment endpoints. In the demo, no money moves." The film's narration and the closing cards changed to match. |
| 7 | Blocker | "In the customer's own words" overstated what is recorded. The Approve button sends a fixed message, and identity is a demo identity. | The deck, the film and the comparison now say "the approval message" and "a later message from the customer". The notes explain that the demo uses a browser demo identity and that a pilot binds the mandate to the customer's sign-in. |
| 8 | Major | "Microsoft Decision-1 on every step" is false. Decision-1 routes, ranks and checks each change before it runs. | The film says Decision-1 "checks each change before it runs". The title slide's promise is now generic, "Every change checked before it runs", because Decision-1's scores are one part of those checks alongside the server's threshold, spend limits and tool boundaries; the closing slide says "Each change checked: Decision-1 scores, the server decides". |
| 9 | Major | The notes claimed Cosmos DB ETags alone make exactly-once enforceable. | The notes now say conditional writes stop two processes from finishing the same purchase, and that they are not, on their own, an exactly-once guarantee. |
| 10 | Major | The competitor comparison was unfair in places. | Cells corrected: agent platforms get a partial mark for order evidence and per-agent tool isolation, and commerce platforms get "not documented" for model-scored checks. The title now reads "Others cover parts of the trust problem. This brings all seven together". The footer says "a category view... not a vendor scorecard". |
| 11 | Major | The four-questions takeaway understated what protocols already provide. | It now reads "Protocols and networks supply identity, tokens and consent formats. Whoever owns the agent still answers all four." |
| 12 | Major | "Decision-1 fails safe" is only true below the bar. | The objection's answer now covers a wrong score above the bar: consent and the server's rules still gate every purchase. |
| 13 | Major | The 7% figure overgeneralised the survey. | It now reads "7% of US and UK fashion and sportswear shoppers". The film's narration names the same population. |
| 14 | Major | Copilot Checkout and Brand Agents lacked their availability qualifiers. | They are now "Copilot Checkout (US) and Brand Agents (beta)". |
| 15 | Major | "Five tests fail in areas unrelated to commerce" downplayed the failures. | The slide now names them (edge telemetry, two memory-retrieval tests, two repository scans) and says neither full suite is green. |
| 16 | Major | The cost answer implied the console shows the full cost. | It now says the console estimates each turn's model cost, not the Azure bill, and that the container apps scale to zero. |
| 17 | Major | Security review appeared only at the pilot stage. | The PoC stage now runs on sample data, with architecture, privacy and security review before any customer data or identity is connected. |
| 18 | Major | The industry slide implied banks, payments and B2B were demonstrated. | Its footnote now says the pattern is shown working in two simulated domains, retail and travel, and that the others need their own integrations. The Travel slide no longer says "proof". |
| 19 | Major | "One Azure Developer CLI flow deploys it all" is false: each app is its own azd project. | It now says each app deploys with the Azure Developer CLI. |
| 20 | Minor | "Independent" adversarial review could be read as a third-party audit. | It now reads "15 rounds of adversarial review by a separate reviewer (not a third-party audit)". |
| 21 | Minor | The model's official name is `Microsoft-Decision-1`. | The written name now uses the hyphen throughout. The narrator still says "Decision One". |

## 2. Visual QA (deck): 30 findings

| Slides | Finding | What changed |
|---|---|---|
| 4, 11, 13, 14, 23 | Diagrams too small to read: 8 to 12 px labels, wasted side margins | All five redesigned in HD by the FAF-Architect-Agent (section 4). They now fill the content width, on transparent backgrounds, with no frame. |
| 12 | The Trip screenshot touched the takeaway strip and showed a raw itinerary ID. The console crop cut a row. | Both crops tightened. The ID is gone and the rows are complete. |
| 26 | A sentence started in lower case in the sources | The source text was rewritten. Sources without a link no longer print a dangling URL. |
| 6, 12 | Pill times didn't match the console durations | Labelled "end to end" ("About 50 seconds end to end"; "~50 s to plan it, end to end"). |
| 2, 8, 18, footers | Light grey text at 2.6:1 contrast | The faint grey was darkened to #6B7A90. Sources and notes now use body grey. |
| 5 | Full-app screenshots unreadable at 45% scale | Replaced by tighter crops of the app panel and the agent console. |
| 9, 10 | Crops cut through rows. Captions were on different baselines. | Crops tightened; both captions share one baseline. |
| 3, 18 | Card bodies started at different heights | A fixed two-line title box, so every body starts at the same height. |
| 2, 7, 17, 21 | Single words left on the last line; a header broken inside brackets | Copy shortened, the header rebroken and the label column widened. |
| 17 | The "not its scope" mark had 1.8:1 contrast | Darkened to #7D8AA0. |
| 16, 24 | "T1–T4" didn't match the demo script, which had no T2 | The script rows are renumbered T1–T3. Slide 16 says "both live journeys". |
| 18, 22, 25 | Duplicate kicker; "Objections" vs "Questions" | The kicker is now "Industries". The section is called "Questions and answers" everywhere. |
| 1 | Shadow band on the hero screenshot; awkward title break | Crop adjusted; the title now breaks as "Trusted / agentic commerce". |

The QA reviewer found that the app's own green, amber and red status colours cover at most about 3% of any slide. They are left unaltered, so every screenshot stays an authentic capture.

## 3. The film

The film reviewer and the external film review both reviewed an earlier 6:10 cut. Their verdict: polished and credible, but not ready to send. These are their findings and what the final 7:44 cut does.

| # | Severity | Finding | What changed |
|---|---|---|---|
| 1 | Blocker | The trust test showed the model declining, but the narration and the callout credited the server. | The clip now says only what it shows: "it declines to place the order". A new scene follows it: "The model declined. The server enforces the rule." It lists eight named server refusals with their automated tests: 12 of 12 passed offline, with an in-memory store, on 4 November 2026, on the deployed build's source (7e2ea62). |
| 2 | Blocker | The captioned copy was an older cut that still said "independent" review. | Both copies are encoded from the same final master and run the same length. The word is gone. |
| 3 | Major | The voice is synthetic and not disclosed; "not a supported Microsoft product" showed for about a second. | The title card and the end card disclose an AI-generated voice (Azure AI Speech). The status note now stays on screen for about ten seconds. |
| 4 | Major | The approval came from a button that sends fixed text, while the receipt says "in your own words". | The shopper and the traveller type their approvals ("Yes, please place the order."), and the narration says "typed in a later message" and "in their own words". |
| 5 | Major | The protocol row implied that the build supports ACP, AP2 or UCP. | The narration and the status scene say "this build doesn't implement ACP, AP2 or UCP". Later, at the owner's request, the status scene was removed (section 6); the film's closing line now places "the protocols you choose" in the pilot, and the deck says plainly that this build doesn't implement them. |
| 6 | Major | The 693% figure was stretched, and "last holiday season" would date. | "In the 2025 holiday season, visits to U.S. retail sites from generative AI tools grew 693%, from a small base." |
| 7 | Major | The 7% card showed "0%" for about six seconds before counting up. | It counts up as the card appears. The source line names the sample: 3,328 US and UK adults surveyed in June 2026, published 16 September 2026. |
| 8 | Major | The proof scene dropped the qualifiers the deck keeps. | "4,256 automated tests passed · 10 known failures, none in checkout or payments" and "15 rounds of adversarial code review · by a separate reviewer, not a third-party audit". "Engineered like payment software" became "tested as if it handled real money". The scene was later removed at the owner's request (section 6); the numbers stay on deck slide 16, with these qualifiers. |
| 9 | Major | The payment caveat was a three-second footnote. | Spoken: "In the demo, no money moves at all." The footnote is larger and stays for the scene. |
| 10 | Major | A chapter title read "Money never moves twice". | "One payment attempt, with explicit recovery." Every chapter title now uses the official name Microsoft-Decision-1. |
| 11 | Major | The Rank card's scores differed from the run shown. | The card uses the scores of the film's own Shopping run (3.3, 2.2, 1.8) and says so. The Decision-1 chapter that held it was later removed at the owner's request (section 6). |
| 12 | Major | The hook was slow: almost a quarter of the film passed before the first live result. | An 18-second cold open from the film's own takes came first: the request, the ranked pick, the exact-total mandate, the confirmed order and the trust test. Later, at the owner's request, both films open on the shift to agentic commerce instead (section 6). The full film drops the cold open, whose footage its live chapters already show, and reaches the live Shopping run at 1:37 rather than 1:55; the teaser keeps the excerpt as its live demo, straight after the shift. |
| 13 | Major | Several scenes opened on an empty canvas. | The first visual of each changed scene now lands within half a second of the cut. |
| 14 | Minor | "Answers all four" overclaimed; "the agent issues a purchase mandate" contradicted the thesis; "with its reasons" implied that Decision-1 explains. | "Shows one way to answer all four"; "the server issues a purchase mandate"; "the agent explains why"; Decision-1 "scores which specialist should take each turn". |
| 15 | Minor | Three phrases transcribed wrongly ("records everyone", "intra-agent", "anything is set"). | Reworded: "records each of them", "agent identity in Microsoft Entra", "before anything goes out". The final mix was transcribed beat by beat (see below). |
| 16 | Minor | "Five days in Lisbon" came back as six days and five nights, one way. | The request is typed: five nights, one-way from Barcelona, with the trip home already booked. The plan, the dates and the booking all match it. |
| 17 | Minor | The disclosure pill covered totals in zoomed shots. | It moves to the bottom-left corner while the camera is zoomed. |
| 18 | Minor | Captions spelled numbers out and broke after "U.S.". | Captions use numerals ($2,000, 693%, 7%, 31 of 31) and never end a line at "U.S." or "U.K.". |
| 19 | Minor | Amber graphics were off-palette. | The UNKNOWN box and the status header now use violet and indigo. |
| 20 | Minor | No music bed. | Declined: the kit has no licensed music. The narration sits at -16.6 LUFS with true peaks at -3.6 dBTP; teams can add a licensed bed. |

**Final checks on the exported films.** All four files decode without errors. The master and the captioned copy run 6:40.5 at 1920×1080, 30 fps, H.264 High with BT.709 tags, AAC stereo at 48 kHz, -16.7 LUFS integrated with true peaks at -4.2 dBTP. The teaser and its captioned copy run 1:40.7 at -16.5 LUFS. The final master was transcribed beat by beat: all 35 beats scored at least 0.85 against the script. On the way, the title line "Trusted agentic commerce, on Microsoft Foundry" kept being heard as "agent at commerce" in the encoded mix. The neural voice renders "agentic" differently from take to take, so the line was re-voiced and the take kept only after it transcribed correctly both on its own and through the film's encoding; it then scored 1.00 in the final mix. Nobody listened to the films with human ears in this process; a presenter should play the first and last 30 seconds before sending. Opening and ending frames were checked with the sound off: the shift's headline, its dated sources, the disclosure line and the call to action read without pausing. The end card holds the call to action for about 11 seconds.

## 4. Diagrams

The owner rejected the first diagrams. The FAF-Architect-Agent, running on Claude Opus 5.5, redesigned them from scratch in HD, and added a simple architecture for the main story and a 16:9 architecture for the film's camera: seven in all. The brief:
- Official Azure icons first, at most about 35 words, and no titles inside the image.
- Each diagram's aspect ratio matched to the slide area it fills.
- Exports 4,800 px wide on transparent backgrounds, plus a 16:9 version of the architecture for the film's camera.
- Every finding above built in: solid lines for what this reference does, dashed for pilot work, Decision-1 checking "each change", no Mastercard adapter, and the Visa adapter prototype marked "offline tests only" and "switched off".

A review of the delivered set found four things, which the agent corrected at the same pixel sizes:
- The detailed architecture numbered "Order" before "Pay". The server writes the payment ledger entry before anything is sent and the order after the rail answers, so step 7 is now "Ledger".
- The consent flow's bottom lane said "Trust test" and quoted the live prompt. In the live trust test the model declined before reaching the gate, so the lane is now "Server test", with the stimulus the tests use: "Request and approve in one message". Its "50% bar" chip now reads "demo threshold".
- Only the catalogue was tagged as simulated, which implied that orders and payments were real. One tag now covers the whole "Your systems" group: "simulated in the demo".
- Gold tags were replaced with a neutral outline, in line with the kit's palette.

A second round, from the external payments-architect review, corrected the payment lifecycle's semantics. A known outcome isn't a successful payment, because a decline is known too. The branch is now "Authorized → Order written once", a "Declined → No order" exit leaves the decision, and recovery reads "If authorized: recover the order", with "declined: release, no order" at reconciliation. The simulated rail's badge "live" became "active demo rail", and the protocol row is tagged "context · pilot work".

A third round, at the owner's request, put the agent team inside Microsoft Foundry. The code agrees: each app's `azd` project deploys the team as a Foundry hosted agent (Responses protocol, with its own Microsoft Entra agent ID), and also deploys the web app on Azure Container Apps, whose API runs the same team itself rather than calling the hosted agent (`shopping-concierge/azure.yaml`, `host.py` and `api.py`). Both architectures now draw the team as a hosted agent inside the Foundry boundary, beside "Latest LLMs", Microsoft-Decision-1 and memory, and Container Apps carries "runs the same agent team". The agent pointed out that an arrow from Container Apps to the Coordinator would say the web app calls the hosted agent, so that arrow now ends at the Foundry boundary. The simple architecture's Foundry cards read "Hosted agent team" and "Foundry Models". No diagram names a model or carries a preview tag.

The simple architecture leads the main story (slide 14). The detailed one is appendix A.

## 5. External review (Codex)

The external review read the 26-slide deck, the first film and 20 primary market sources. Its verdict: "worth a discovery meeting, not yet a convincing decision to fund a pilot". Each finding was accepted and implemented:
- **Travel scope (C1, S1, V1).** The deck and the film use a typed five-night, one-way request, with matching dates, items and receipts.
- **Comparison (C2, S3).** The "covers all seven" category matrix is gone. Slide 17 is now "Buy, build or combine": named offerings, where each fits, and how each relates to this reference, with no scores. The claim that no one else gives brands their own agent is gone.
- **Payment claims (C3, S2, V3).** "Money never moves twice", "exactly once" and "never spend" are replaced with what this build does: one payment attempt per purchase, and an unknown outcome held for reconciliation. The Visa work is an offline-tested adapter prototype that has never called Visa Intelligent Commerce. (A separate Cybersource sandbox authorization and its reversal, built by this code, was a processor check, not a Visa Intelligent Commerce result.)
- **Decision-1 (C4, S8, V8).** Scores are signals, not certainty. The bars came from a small diagnostic sample, and a pilot measures false accepts and false rejects. Slide 10's qualification is larger.
- **Value and pilot (C5, S4, V6).** A new slide 21 is a pilot scorecard: one journey, five measures against a baseline, who brings what, thresholds agreed in advance, and a go or no-go decision. The film's close asks for an envisioning workshop.
- **Trust proof (C6, S5, V2).** Slide 9 separates the model declining from a replayed approval that still made one order, and names the server tests. The film adds the gate scene. Wherever the gate tests appear (slides 9 and 25, both short decks, the film's gate scene and the teaser), they are labelled as run offline with an in-memory store, on source 7e2ea62, on 4 November 2026, and the notes cite the run log in [evidence/](evidence/).
- **Cold open and teaser (C7, V5).** The film first opened on the live outcome, with a short teaser cut for forwarding. At the owner's request, both films now open on the shift to agentic commerce, and the teaser keeps the live excerpt as its demo (section 6).
- **Diagrams and legibility (C8, S7).** HD diagrams, the simple architecture in the main story and the detail in the appendix, a 12-slide executive deck, and (after the customer role-play) a 13-slide payments deck, each ending with the two sources slides.
- **Market accuracy (C9).** The 7% survey population, distinct stat types (forecast, referral traffic, survey), and OpenAI's March 2026 shift to discovery with merchant checkout.
- **Boundaries (C10, S6, S9).** Demo identity, the unsigned export, the Visa prototype and the cost answer are stated where each claim is made.
- **Next step (C11).** "Ask your Microsoft account team for an envisioning workshop: one journey, its guardrails and a pilot scorecard." No contact or URL is invented.

## 6. Later Codex rounds, and the cited speaker notes

The Codex review kept checking the exported files every 30 minutes. Its last residual findings were fixed in the final cut:
- **C9.** Slide 2 now reads "in a survey of 3,328 US and UK adults about fashion and sportswear", without presenting 3,328 as the exact base of the 7%.
- **TR1.** Appendix F keeps a known partial booking (flight ticketed, hotel unavailable) explicit, with owned recovery or compensation. Only a genuinely uncertain supplier outcome is reconciled.
- **C2.** Slide 17's footer covers Sep 2025 to Jul 2026, and the research companion lists the Brand agents overview (updated 17 July 2026).
- **N1.** In the short decks, a note that points to appendix A now names the main deck's slide 24.
- **N2.** The closing notes no longer cite the 7% statistic, which the payments deck doesn't carry, and they ask for the same envisioning workshop as the slide.
- **T2.** The teaser's live demo excerpt captions its payment excerpts "Simulated payments · Visa adapter prototype tested offline only; switched off", so the teaser stands alone.
- **D1, optional.** The film's recovery card now reads "An owned recovery reads the payment record", matching the deck's notes.

Every slide's speaker notes now cite their sources: numbered markers in the text, and the slide's own source list at the end, so a slide keeps its citations when it is copied into a shorter deck. There are 61 sources: 37 public ones, with dates and URLs, all checked on 4 November 2026, and 24 pieces of dated, scoped evidence from this solution (captures of the deployed apps, the consent-gate run log, tests, code and records). Appendices G and H list the public ones. Citing every claim turned up six statements that needed tightening:
- The 31-of-31 mutation controls ran against `3bbcba4`, the build just before the deployed `7e2ea62`. A second run against `7e2ea62` was stopped after 19 of 36 controls, all caught.
- "Never called Visa" became "never called Visa Intelligent Commerce", because a separate Cybersource sandbox authorization and reversal did take place.
- "Tokens are signed in Key Vault" became a description of the switched-off rail's signing design: a digest in, a signature out.
- The live journeys were re-verified on 3 and 4 November, not only on 3 November.
- The PYMNTS merchant figure now names its sample (1,185 merchants) and its sponsor (Visa Acceptance Solutions). Two uncited industry-gap claims were removed.
- A stop by Decision-1 is shown in the agent console, not the trust panel.

A separate visual reviewer then checked every changed slide. It found no blockers. The one major finding was slide 9's screenshot cutting a line of the agent's reply in half; it was re-cropped to the full reply. Two punctuation slips and slide 4's appendix pointer were also fixed.

The 03:30 check of those exports found two more points, both taken:
- **SCA1.** The SCA answers (slide 7's notes and the appendix E card) now say a pilot integrates the payment partner's SCA flow: two or more independent factors, with dynamic linking to the amount and payee. A passkey may be part of that flow. They cite Articles 4, 5 and 9 of Regulation 2018/389, read in the adopted text; the regulation is dated as adopted 27 Nov 2017 and published 13 Mar 2018.
- **Cosmos DB.** "Every write is conditional on the version read" was wrong, not just under-cited: the store's default write is an unconditional upsert. The notes now say the writes that decide a purchase are conditional: an order is created only if its id is free, a mandate is redeemed by a delete only one caller can win, and a record is replaced only on a matching ETag. They cite the store code.

The PYMNTS figure now reads "said they could", since it is a merchant self-report. Two notes that called the consent gate "the guarantee" now say "the rule", as the film does.

**The owner's changes, 4 November 2026.**
- **The title slide.** Its promises no longer single out Microsoft-Decision-1, which is one part of the checks: "Every change checked before it runs" replaces "Microsoft-Decision-1 checks each change". The film's title card says the same.
- **Both films now open on the shift to agentic commerce.**
  - The full film runs the shift, the four questions, the title, the two concierges and the live runs, for 7:27.6. Its cold open is gone, since the same footage plays in the live chapters.
  - The teaser runs the shift, a live demo excerpt, the server's tested rules and the call to action, for 1:40.7. It is longer than the earlier 1:11.7 because the shift (37 seconds) replaces the title.
  - The opening scene names the film and discloses the AI-generated voice from the first second, since the title card no longer opens the film.
  - Narration, captions and every recorded take are unchanged; the film was re-timed, not re-voiced.

**The owner's second round of changes, 4 November 2026.**
- **No "preview" in the slides or the films, and no model name.**
  - Memory's preview tag is gone from the diagrams, slides 14 and 15, appendix A and the film's architecture scene, without claiming general availability. Its status stays in the research companion, and the README tells presenters to answer a direct question from Microsoft Learn.
  - "GPT-5.4" became "Latest LLMs" in the diagrams, slide 5's pill, slide 15's tile and the film's intro card. The notes and the narration add that the chat model is a deployment setting (`AC_MODEL_DEPLOYMENT`), so moving to the latest LLM is a configuration change, followed by a re-run of the evaluations. The deployed build ran gpt-5.4, which the README gives presenters if asked.
  - The hosted-agent source is now the Microsoft Learn page on Foundry hosted agents with Agent Framework (updated 22 October 2026), because the blog post cited before named a model in its title and address.
- **The agent team is shown in Microsoft Foundry.** Slides 5, 11, 14, 15 and appendix A now say the team is deployed to Foundry as a hosted agent; slide 14, appendix A and the film's architecture scene add that the web app's API runs the same team. Two new solution sources cite the deployment files and the model setting.
- **The film's "Quality and status" scene is gone.**
  - Its test numbers stay on deck slide 16.
  - Its statement that this build doesn't implement ACP, AP2 or UCP moved into the closing line: "a pilot connects your catalogue, your sign-in, your payment partner and the protocols you choose".
  - The other disclosures stay where they were: the simulated-money footers, the Visa prototype "switched off" in the architecture, and the end card.
- **Result.** The full film runs 7:14.5 over 13 scenes. Five narration lines were re-voiced: the intro's team line, the three architecture lines and the closing pilot line. All 38 beats score at least 0.85 against the script; the lowest, 0.89, is an unchanged line. The teaser is unchanged. The deck cites all 63 sources; its notes match the readable copies; and no slide text, note, alt text or raw slide XML in any of the three decks contains "preview" or a model name. Brand Agents keeps its "(beta)" label, because that is another product's published status.

**The owner's third round of changes, 4 November 2026: Decision-1 is one part of the solution.** The owner asked to remove the focus on Microsoft-Decision-1, because it is just one part of the solution.
- **Deck.**
  - Slide 10 was a Decision-1 slide. It now explains the title slide's second promise, "Every change is checked before it runs", in three layers: the specialist's own tools, a model score (Decision-1, a Foundry model) and the server's rules. Its honesty notes stay: scores are signals, the bars came from a small sample, and a pilot measures false accepts and false rejects.
  - Elsewhere, Decision-1 no longer heads anything:
    - Slide 5's pill reads "Latest LLMs, every change checked".
    - Slide 6 says "Ranked by fit".
    - Slide 12's statistic reads "11 tools; each change checked".
    - Slide 18's pattern and slide 22's card read "every change is checked" and "scored first; the server decides".
    - Slide 19 says "real agents and models".
    - The agent-team diagram's badges read "Routes each turn" and "Every change checked first", and the ecosystem's fourth pillar is "Guardrails".
  - In the main story, the name now appears only on slide 10, once, and on slide 15, among the Foundry models. The appendix's demo script, questions and Travel notes still name it, because customers ask.
- **Film.**
  - The Decision-1 chapter is gone. The intro card and the fit chain say "Every change checked"; the close card says "Each change checked: scored first, then the server decides".
  - Six narration lines were re-voiced so they no longer name it: the intro, the shopping fit and cart lines, the trust test, the Travel line and the fit pattern.
  - The live chapters were recorded again against the deployed apps, because their callouts named Decision-1 six times. The callouts now say what each step shows, for example "A fit score for each candidate" and "Action check: 91% approve". The app's own interface still labels its scores "Decision-1".
  - The teaser's live excerpt was rebuilt from the new takes. The narration names Microsoft-Decision-1 once, in the architecture, as one of the Foundry models.
  - The detailed architecture still shows it in the flow, routing and checking, because that is what the code does.
- **Result.** The full film runs 6:40.5 over 12 scenes, and the teaser 1:40.7. All 35 beats score at least 0.85; the lowest, 0.89, is an unchanged line. The new takes are separate live runs: the Shopping take picked a different laptop (order ORD-WR7282, $1,801.05), and the Travel take booked AC-G7UWCJ for $624.50.

**The owner's fourth change, 4 November 2026: no slide footers.** The repeated footer ("Trusted agentic commerce on Microsoft Foundry · Reference solution, sandbox PoC") and the page numbers are gone from every slide in all three decks.
- **Moved into the slides.** Two footer lines carried review fixes. Slide 17's dated sources (C2) now sit under its comparison as a short note, and slide 25's test scope (C6), "12 of 12 passed offline (in-memory store, source 7e2ea62, run 4 Nov 2026)", is its lede.
- **Dropped.** The footer source lines on slides 4, 10 and 15. Their sources stay in the speaker notes and appendices G and H.
- **Kept.** The title and closing slides keep their "field-built reference solution, not a supported Microsoft product" lines. They belong to those slides' design rather than the repeated footer, and the deck goes to customers.

## What was deliberately not changed

- **The promise of consent.** The tagline became "place an order only when the customer says yes", which the demo and the server tests show. The title slide still qualifies it: field-built PoC, simulated money, not a Microsoft product.
- **The industry slide's three undemonstrated industries.** They stay because they are where account teams will take this. They are labelled as where the pattern applies, not as demonstrated references.
- **The four questions.** They remain the deck's spine. The answer to them was made more precise, but the framing stayed.

## Product findings to fix before a pilot

These came up while recording, not in the material itself:
1. **The "Best match" badge.** In some runs, the badge on the shop grid sits on a different product from both Decision-1's top fit score and the agent's pick. For example, in one run the badge was on a laptop scored 3.5/4 while another scored 3.7/4 and was recommended. It is a display inconsistency, with no effect on consent or payment. The film's recorder only accepted takes where the three agree.
2. **The security doc on tracing.** [../../08-security.md](../../08-security.md) says traces carry no message text. The code records prompts and replies by default (see finding 2).
3. **Confirmation IDs in replies.** The agents sometimes print the single-use confirmation ID (cnf-…) in a chat reply. It is simulated and expires after one use or ten minutes, but a pilot should keep it out of replies.
4. **Trip shape.** The Travel starter asks for "five days" without saying one-way, and a request for a round trip was priced one-way in one run, although the flight tool supports return dates. The kit types an explicit one-way, five-night request; a pilot should test round trips.
5. **Time zones.** Flight arrival times ignore the time-zone change: a 13:00 Barcelona departure shows Lisbon 15:06, but the local arrival is about 14:06, and the day plan inherits it. Found by the travel CTO persona in the customer role-play; slide 12's notes and appendix F say so.
