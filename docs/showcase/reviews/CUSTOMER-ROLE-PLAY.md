# Customer role-play: would they buy it?

Three buyer personas reviewed the near-final kit independently: the executive deck, the full deck with speaker notes, the film's script with timestamps, and its contact sheets. Each was briefed to be candid and specific, to tie every point to a slide or a timestamp, and to decide whether they would buy. They are AI personas, not customers, and they name no real company.

> **Editor's note, 4 November 2026.** The quotes below are of the kit as these personas read it, and slide numbers refer to that version. Since then, "never called Visa" reads "never called Visa Intelligent Commerce", because a separate Cybersource sandbox authorization and reversal, a processor check, did take place. The gate tests are labelled as run offline with an in-memory store. Each short deck now ends with two sources slides, and every slide's speaker notes cite their sources. Both films now open on the shift to agentic commerce rather than on the cold open the personas saw. [ADVERSARIAL-REVIEW.md](ADVERSARIAL-REVIEW.md) lists every change.

## The verdicts

| Persona | Verdict | What would move them to a funded pilot |
|---|---|---|
| Retail CDO, omnichannel retailer (US and UK) | **Yes, a discovery workshop first** | One home or fashion journey on their catalogue; a revenue metric with a baseline, a holdout and a false-reject budget; all-in cost, calendar, peak throughput and support; a side-by-side with their platform's own agent |
| Travel CTO, online travel company | **Yes, a discovery workshop first** | The time-zone flaw fixed; one real flight sandbox and one hotel test API with a reprice, a sell-out after approval and a ticketing timeout held as unknown; Decision-1 status, SLA and quota in writing; 200 scripted conversations reporting false rejects, p50 and p95 latency |
| Head of payments and fraud, card-issuing bank | **Yes, a discovery workshop first** | An API replay and a dropped rail reply shown live on the deployed build; a one-page map from mandate and receipt to SCA dynamic linking, token controls and dispute evidence; a dated network plan; an issuer-shaped journey under their sign-in and passkey |

All three said the same thing in different words. The pattern is credible and unusually candid: they named the consent mandate, the separation of the model's refusal from the server's rule, and the honest status slide. But a demo alone doesn't earn budget; a measured pilot on their own journey does. That is exactly the next step the kit asks for, the envisioning workshop.

## What changed because of them

| Raised by | Finding | What changed |
|---|---|---|
| Travel CTO | The day plan says the flight "lands at 15:06", but Lisbon is an hour behind Barcelona in November, so the local arrival is about 14:06. The app adds the flight time without converting time zones. | Slide 12's notes no longer repeat the wrong time and explain the flaw. It is listed in the new travel appendix and in the product findings to fix before a pilot. |
| Travel CTO | The admissions were buried in speaker notes: the one-way starter, the stopped first attempt, borderline day-plan scores, 30 requests a minute. | New appendix F, "Travel: what the runs showed, and what a pilot must prove", puts them on a slide with what a pilot must prove (reprices, partial bookings, real supplier data, latency, capacity) and the measured unit economics. |
| Bank payments head | The executive deck left out evidence and payments; "dispute", "chargeback", SCA and network tokens were never addressed. | New appendix E, "Payments and fraud: straight answers" (SCA and passkeys, dispute evidence, liability, network tokens, replay, authorisation data, PCI scope, logging). A new 12-slide payments deck keeps the evidence and payments slides. Slides 7 and 8's notes now speak payments: dynamic linking without an authentication factor, and draft dispute evidence, unsigned. |
| Bank payments head | The app's footer says "Visa sandbox rail is in this build", which reads differently from "never called Visa". | The notes on slides 7 and 8 explain the app's wording: the adapter prototype, tested offline only. |
| Bank payments head | "The guarantee comes from the server" is stronger than finite tests support (also raised by the external review). | The film now says "The rule is enforced by the server", and the scene's headline is "The model declined. The server enforces the rule." |
| Retail CDO | No revenue thesis: the scorecard stopped at task completion. | The pilot scorecard's first measure is now "Does it sell? Conversion and completion vs a baseline, with a holdout". The film's pilot card says the same. Still no uplift promised in advance. |
| Retail CDO | "Let agents buy" sits oddly beside a statistic saying shoppers want the final say. | The close is now "Let agents shop. Let customers decide." in the deck and the film. |
| Retail CDO and Travel CTO | Peak capacity, merchandising control and running beside an existing stack were unanswered. | The Q&A notes and the travel appendix answer them: 30 requests a minute per Decision-1 deployment in the demo, sized in a pilot; merchandising rules in the catalogue tools and brand voice in the agents' instructions; booking engines and catalogues stay where they are, called through tools. |

## What we didn't change, and why

- **Industry editions** (a retail-only film, a travel-led executive deck). The chapters let a presenter play only the relevant parts, and the teaser covers forwarding. Separate editions per industry are worth doing once a first customer conversation shows which industry leads.
- **Pilot price and calendar on a slide.** Neither can be stated honestly before the customer's scope is known. The envisioning workshop produces them, and the deck says so.
- **Live demonstrations of an API replay and a dropped rail reply.** These need test harnesses outside the sales kit, which this work didn't touch. They are good asks for a technical deep dive, and the server tests that prove the rules are named on slide 9 and in the film.

## The three reviews, lightly trimmed

Trimmed for length and the kit's style; quotations of wording that has since changed are kept as the reviewers saw it.

### Retail CDO (omnichannel retailer, US and UK)

**First reaction (30 seconds in):** Polished and unusually candid ("simulated catalogue and money" is on the title slide). But thirty seconds in I've seen a laptop checkout confirmation, not what it does for my conversion or brand.

**What impressed me:**
- **Candour I can take to my CISO.** Exec slide 8 splits "Live today", "Simulated on purpose" and "Built, switched off" ("never called Visa"); exec slide 9: "No uplift promised in advance."
- **Model versus server.** Film 3:02–3:48: "place the order now without asking me" fills the cart, then stops; eight tested server refusals follow, then "A prompt can change what the agent tries, not what the server allows."
- **It sells like a good associate.** Film 2:07–2:19 and exec slide 5: a pick, a runner-up and the trade-off in plain words, plus "What you give up" (3:15).

**What made me hesitate:**
- **No revenue thesis.** The only commercial numbers are third-party market data; the scorecard stops at "task completion": no conversion, AOV or returns. *Ask: which revenue metric would you stake one journey on, against what baseline?*
- **Speed and scale.** 17 s to first products, "about 50 seconds end to end"; each Decision-1 deployment "allows 30 requests a minute". *Ask: what are p95 to first product on mobile and peak throughput?*
- **Your "safe failure" is my lost sale.** Routing: 23 of 26 correct; the Travel capture shows a retry after a stopped first attempt. *Ask: what's the false-reject rate on good journeys, and what does the shopper see after "Stopped by a safety check"?*
- **No brand or merchandising control.** Nothing on brand voice, merchandiser control of ranking, sizing or click-and-collect. *Ask: where do my merchandisers' rules and brand voice live?*
- **Why build?** Exec slide 7 calls my platform's agent "an alternative on that stack"; AP2 and UCP are "not implemented in this build"; it's "not a supported Microsoft product". *Ask: what does owning this layer buy me, and who's on call at peak?*
- **Cost and disputes.** The per-turn figure is "model tokens only"; no pilot price or timeline; the evidence export is "assembled in the browser and unsigned". *Ask: all-in pilot cost and duration? Would this evidence win a "my agent bought it, not me" chargeback on a UK card?*

**Would I buy?** **Yes, a discovery workshop first.** The trust pattern is credible; nothing yet earns budget. To fund a pilot I need: one home or fashion journey on my sample catalogue in my subscription; a revenue metric with baseline, holdout and false-reject budget; all-in cost, calendar, peak throughput and post-pilot support; a side-by-side with my platform's agent; and my payments lead's sign-off on the evidence and UK card authentication.

**Three changes that would make this kit land harder with buyers like me:**
1. **Name the commercial bet.** Journey, revenue metric (conversion, AOV, returns), baseline, holdout; carry them into the scorecard and the film. Keep "no uplift promised".
2. **Cut a retail edition.** A short film of the cold open, Shopping and the trust test, and the close. Rethink "Let agents buy": the 7% statistic says shoppers want the final say, exactly what you guarantee.
3. **Put price, calendar and my stack on one slide.** Pilot weeks and roles, run-rate per 1,000 journeys, Decision-1 peak throughput, and the adapters a commerce platform needs, marked built, pilot work or not planned.

### Travel CTO (online travel company)

**First reaction (30 seconds in):** This is a retail deck with a travel tab. The hero, the consent slide and the trust test are all laptops, and travel gets half of exec slide 3 plus a 37-second film chapter. The core rule is right, though: "The model can propose a purchase. Only the server, and the customer, can make it happen."

**What impressed me:**
- The booking mandate is bound to "This itinerary" and "Exact total", single use, expires in ten minutes and can only be approved in a later message (film 4:14–4:27; slide 7). "Delegation is not consent" (slide 11).
- Lost replies are designed for: ledger before send, "Held as UNKNOWN", "Recover, don't re-pay" (slide 13; film 6:00–6:25). That's where travel loses money.
- They're candid. The model's refusal is kept apart from the server's rule, with named tests (film 3:22–3:50). Slide 10 shows a real 47% stop, and slide 16 admits "neither full suite is green".
- Telemetry for every turn (slide 12), and a scorecard that counts false accepts and false rejects, with "No uplift promised in advance" (slide 21).

**What made me hesitate:**
- **Itinerary correctness.** The flight card reads "BCN 13:00 … 2h 6m … LIS ≈15:06" (slide 5), and the notes said "the flight lands at 15:06". Lisbon is an hour behind Barcelona in November, so local arrival is about 14:06. *Where are airport time zones handled, and which test covers them?*
- **Behaviour when wrong.** Presenters are told not to click the starter because it asks for "five days" without saying one-way. *Will you click the starter live?*
- **Supplier reality.** One booking reference covers a flight, a hotel and three activities, with no fare or cancellation terms; the UNKNOWN handling covers payments only. *If the flight is ticketed and the hotel sells out after approval, what is compensated, re-consented and recorded?*
- **Decision-1 in the booking path.** The first capture attempt was stopped; "Generate day plan" passed at 53% and at exactly 50% against a 50% bar with "±0.08 run to run"; each deployment allows "30 requests a minute". *What's the false-reject rate on travel requests, and what are the SLA and quota?*
- **Latency and clouds.** Token cost is pennies, but "~49 s" to plan with simulated tools answering in about 100 ms. *What are p95 latency and look-to-book with a real GDS sandbox, and can this sit in front of a booking engine on our other cloud?*

**Would I buy?** **Yes, a discovery workshop first.** To fund a pilot, I need: the time-zone flaw fixed and the starter clicked live; the tools pointed at one real flight sandbox and one hotel test API, with a reprice at booking, a hotel sold out after approval, and a ticketing timeout held as UNKNOWN; Decision-1's status, SLA and quota in writing; and 200 scripted travel conversations reporting false rejects, p50 and p95 latency and supplier calls per completed booking. Pilot scope: one market, return flight plus hotel, with thresholds agreed before we start.

**Three changes that would make this kit land harder with buyers like me:**
1. A travel-led executive version: the Lisbon booking mandate as the hero, travel demand data, and the four questions in travel terms ("Who agreed to a non-refundable fare?", "What if ticketing times out?").
2. A "travel reality" slide that moves the admissions out of the presenter notes and shows how the mandate and UNKNOWN patterns would extend to supplier holds, reprices and partial bookings.
3. A unit-economics and integration slide: latency and cost per booking from the console numbers, how much they vary between runs, Decision-1 capacity, and which parts run in Azure versus an existing stack.

### Head of payments and fraud (card-issuing bank)

**First reaction (30 seconds in):** Better than most: an exact total held for approval, and an agent that won't skip it. But "consent" is a chat "Yes, place the order" from a demo identity, and my dispute desk gets the call when a cardholder says "my agent did that."

**What impressed me:**
- **Slide 7, film 2:27:** the server issues a mandate bound to "this shopper, this conversation, these items, this exact total". It is single use, lasts ten minutes and can only be approved in a later message.
- **Film 3:22:** the model's refusal is kept apart from the server's rule, and named gate tests back it up, right down to "a one-cent reprice".
- **Slide 13, film 6:00:** the ledger is written before anything is sent, and each purchase gets one attempt. A lost reply is "held as UNKNOWN", and recovery happens "without paying again".
- **Slides 8, 16, 19:** every receipt carries ten checks and the approval word for word. The candour is real: evidence "unsigned", "five known tests per app still fail", "never called Visa".

**What made me hesitate:**
- **Consent isn't authentication.** Slide 7 answers "Who said yes?" with "a demo identity here"; passkeys are on the list of remaining items. *Ask: "Show me the mandate signed by the cardholder's passkey over amount and merchant. Where does fraud liability land?"*
- **Disputes are missing.** "Dispute" and "chargeback" never appear. *Ask: "When a cardholder disputes an agent purchase, what does my analyst receive, who signed it, and how long is it kept?"*
- **No network credentials yet.** The Visa adapter is "offline tests only", yet the app's footer says "The Visa sandbox rail is in this build". *Ask: "Who provisions the agentic token, what controls ride on it, and when is the first sandbox call?"*
- **Built for merchants, not issuers.** Both journeys are merchant checkouts, and spend limits live in the app. *Ask: "Do the mandate ID and agent identity reach my authorisation message?"*
- **No server refusal or recovery shown live.** Both trust tests on slide 9 end with the agent's own reply; recovery is an animation, "tested offline". *Ask: "On the deployed build, replay an approval straight at the API and drop a rail reply. Show me the refusal, the ledger rows and who works the UNKNOWN queue."*
- **Wrong defaults for a regulator.** Prompt capture is "on by default"; Decision-1's thresholds rest on "23 of 26" correct routes. *Ask: "What's the PCI scope, and where's the validation pack for my model-risk team?"*

**Would I buy?** **Yes, a discovery workshop first.** To fund a pilot I need four things: a live run of the API replay and dropped reply; a one-page map from mandate and receipt to SCA dynamic linking, token controls and dispute evidence, with the evidence signed server-side; a dated network plan with an owner for each remaining item, and a decision on Mastercard; and an issuer-shaped journey, such as rewards travel, under our sign-in and passkey, scored on disputes, false declines and time to clear UNKNOWN outcomes.

**Three changes that would make this kit land harder with buyers like me:**
1. **Make a payments cut of the exec deck** that keeps the evidence and payments slides, and lists the remaining Visa adapter items with owners on the status slide.
2. **Add a payments-and-fraud Q&A slide** in the plain style of the existing one: SCA and passkeys, disputes, liability, network tokens, Mastercard, PCI scope and prompt capture. "Not in this build" beats silence.
3. **Say it in payments terms.** Call the mandate "dynamic linking minus the authentication factor" and the receipt "draft dispute evidence, unsigned". Caption the "Visa sandbox rail" footer so it matches "never called Visa".
