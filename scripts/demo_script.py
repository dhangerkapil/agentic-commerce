#!/usr/bin/env python
"""The narration and shot list for the two demo videos.

Separated from the renderer because this file is the part that gets *read* -- every
sentence here is a claim that ships, and a reviewer should be able to check the script
without reading any Pillow code.

## The rule every line in this file follows

A sentence may only assert something that was executed and observed, or that is visible
on the frame it sits under. Where the honest statement is "the code exists but has never
run", the narration says that -- the closing beat of both films does exactly that about
deployment. A film about not over-claiming cannot over-claim.

Numbers come from the blog post, which in turn comes from stored evaluation run
artefacts. They are not re-derived here; if they move there, they move here, and
`check_narration.py` is what notices.

## Notation

`[[400]]` inside narration is a 400 ms break. Breaks are written into the script rather
than tuned in the renderer because a pause belongs to the sentence: it survives a
re-render, and it is reviewable as text.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DISCLAIMER_LONG = (
    "Simulated inventory and simulated money — no supplier or merchant is "
    "contacted, and no payment is taken."
)


@dataclass
class Beat:
    """One narrated beat.

    Duration is not set here. It is whatever the synthesized narration turns out to be,
    plus the pads -- which is the whole reason the films are allowed to be six minutes
    long without anyone counting seconds by hand.

    ``focus`` is (cx, cy, zoom) in normalised source coordinates for UI captures: the
    shot opens on the whole frame and eases in toward that point. Diagrams ignore it and
    are fitted whole, because a diagram that is panned is a diagram nobody can read.
    """

    say: str
    image: str | None = None
    diagram: str | None = None
    title: str = ""
    sub: str = ""
    kicker: str = ""
    card: bool = False
    chapter: str = ""
    lines: list[str] = field(default_factory=list)
    table: list[tuple[str, ...]] = field(default_factory=list)
    focus: tuple[float, float, float] = (0.5, 0.5, 1.0)
    pad_before: float = 0.45
    pad_after: float = 1.0


# ---------------------------------------------------------------------------------
# Travel Concierge
# ---------------------------------------------------------------------------------

TRAVEL: list[Beat] = [
    Beat(
        card=True,
        kicker="MICROSOFT FOUNDRY",
        title="Travel Concierge",
        sub="From one sentence to an itinerary somebody can actually book.",
        lines=["20 in-image tools + a Foundry toolbox  ·  a priced, confirmable itinerary  ·  every step measured"],
        chapter="Introduction",
        pad_before=1.0,
        say=(
            "This is the Travel Concierge. [[300]] An agent built on Microsoft Foundry "
            "that takes a trip described in one sentence and turns it into a priced "
            "itinerary somebody can actually book. [[500]] Twenty tools inside the "
            "container image, a Foundry toolbox with four skills and a memory store "
            "beside them, a two-step confirmation gate, and every step of it "
            "measured. [[400]] Everything you "
            "are about to see is simulated. No supplier is contacted, and no payment "
            "is taken."
        ),
    ),
    Beat(
        card=True,
        kicker="THE PROBLEM",
        title="Booking a week away is not one decision",
        sub="It is about forty — and all of them are stateful.",
        chapter="The problem",
        say=(
            "Booking a week away is not one decision. [[300]] It is about forty. "
            "[[500]] It starts with something vague. Five days somewhere warm in "
            "March, around two thousand dollars, and I do not want to change planes "
            "twice. [[500]] Then come the tabs. Flights on two aggregators, because "
            "neither one lists every carrier. Hotels on a third, sorted by a price "
            "that does not yet include the resort fee. [[400]] None of those steps is "
            "difficult. [[300]] All of them are stateful. The budget set at the start "
            "has to survive to the end, and every swap invalidates four things you had "
            "already decided."
        ),
    ),
    Beat(
        card=True,
        kicker="WHAT AN AGENT CHANGES",
        title="Three things, specifically",
        sub="Not “you can talk to it”.",
        lines=[
            "1  ·  it carries constraints across steps",
            "2  ·  it decides which tools to run, and in what order",
            "3  ·  it can act, not only advise",
        ],
        chapter="The problem",
        say=(
            "So what does an agent actually change here? [[400]] Three things, and they "
            "are worth naming precisely. [[500]] First, it carries constraints across "
            "steps. The budget and the no-double-connection rule are stated once and "
            "still true eleven tool calls later. [[400]] Second, it decides which tools "
            "to run and in what order. The model picks, and the platform records what it "
            "picked, so the choice can be scored later rather than assumed correct. "
            "[[400]] Third, and this is the one that makes it commerce rather than "
            "search with better manners, [[200]] it can act. [[400]] Which also means "
            "being wrong now has a cost."
        ),
    ),
    Beat(
        diagram="11-flow-travel.png",
        title="The request path",
        sub="Only the services the implementation actually uses are drawn.",
        chapter="Architecture",
        say=(
            "Here is the whole request path. [[400]] A React single-page app talks to a "
            "FastAPI backend. The backend builds the concierge once at start-up and "
            "holds it for the life of the process. [[400]] The concierge runs a model "
            "from a Foundry project with two tool surfaces bound to it: twenty Python "
            "tools in this image, and a versioned Foundry toolbox reached over one MCP "
            "session, carrying four skills the model pulls when it needs them. [[400]] "
            "It loops until the model stops asking for tools. [[400]] Durable state goes "
            "to Cosmos DB, partitioned by traveller. Spans go to Application Insights. "
            "[[500]] Every box on this diagram is a service the implementation actually "
            "uses. There is an automated check that walks every identifier drawn here "
            "and fails if it cannot find it in the source."
        ),
    ),
    Beat(
        diagram="04-tool-orchestration.png",
        title="Two tool surfaces, sorted by what they can damage",
        sub="Three tiers: persist nothing, write the offer cache, write money.",
        chapter="Architecture",
        say=(
            "The tools are not a flat list, and they are not even in one place. [[400]] "
            "The Foundry toolbox holds a read-only web connection and the four skills; "
            "nothing reachable through it can write. [[400]] The twenty tools in the "
            "image are then sorted into three tiers by what they can damage. [[400]] "
            "Tier one persists nothing. Tier two writes the offer cache. Tier three "
            "writes durable state, or money. [[400]] That split is a trust decision, "
            "not a packaging one. [[500]] "
            "And that middle tier carries the single most important design decision in "
            "the whole system. [[400]] Search flights, search hotels and search "
            "activities each return offers, and write every price they returned into a "
            "cache keyed by offer id. [[400]] The itinerary and budget code later "
            "resolve those ids. [[500]] Which means the number on the user's budget bar "
            "was returned by a search tool. [[300]] It was never produced by a model."
        ),
    ),
    Beat(
        image="ui-travel-01-start.png",
        title="It starts with a sentence, not a form",
        sub="Destination, dates, budget and constraints arrive in plain language.",
        focus=(0.26, 0.72, 1.14),
        chapter="Walkthrough",
        say=(
            "So let us run it. [[400]] There is no date picker and there are no "
            "dropdowns. The destination, the dates, the budget and the constraints all "
            "arrive in plain language, [[300]] and the agent extracts them into "
            "structured slots that get threaded through every subsequent call."
        ),
    ),
    Beat(
        image="ui-travel-02-itinerary.png",
        title="Fourteen tool calls in one turn",
        sub="search_flights, search_hotels, search_activities, add_to_itinerary, check_budget — 14/14 ok.",
        focus=(0.84, 0.76, 1.34),
        chapter="Walkthrough",
        say=(
            "One turn, fourteen tool calls. [[400]] Search flights, search hotels, "
            "search activities, add to itinerary, check budget. [[400]] Fourteen out of "
            "fourteen succeeded, in twenty-eight milliseconds of tool time. [[500]] "
            "This panel is not a debug view that got left in. It is the same event log "
            "every number in this project is derived from."
        ),
    ),
    Beat(
        image="ui-travel-02-itinerary.png",
        title="The itinerary is an object, not a paragraph",
        sub="Priced at $4,577 against a $4,500 budget — and the agent says so.",
        focus=(0.585, 0.38, 1.34),
        chapter="Walkthrough",
        say=(
            "The itinerary is a durable object, not a paragraph of prose. [[400]] It "
            "survives turns, it is re-priced whenever it changes, and modifying it is a "
            "first-class operation rather than a new conversation. [[500]] Here it has "
            "come out at four thousand five hundred and seventy-seven dollars against a "
            "four thousand five hundred dollar budget. [[400]] The agent does not round "
            "that away or quietly drop it. It says the trip is over budget, and then "
            "offers three specific ways back under."
        ),
    ),
    Beat(
        image="ui-travel-02-itinerary.png",
        title="Every stage of the turn is a span",
        sub="Intent, planning, tool selection, orchestration, response — timed individually.",
        focus=(0.84, 0.30, 1.36),
        chapter="Walkthrough",
        say=(
            "And every stage of that turn is a span. [[400]] Intent, planning, tool "
            "selection, orchestration, response — timed individually rather than as "
            "one opaque call. [[400]] That matters more than it sounds, and later in "
            "this film there is a finding that turns on it."
        ),
    ),
    Beat(
        diagram="06b-confirmation-gate.png",
        title="The gate the model cannot talk its way around",
        sub="Issue a confirmation, require it back, expire it.",
        chapter="Safety",
        say=(
            "Before anything gets booked, here is the control that stops it. [[500]] "
            "Request booking issues a confirmation with a time-to-live and returns the "
            "id. Confirm booking will not run without that id handed back. [[400]] The "
            "gate is a property of the application, not a sentence in the prompt — "
            "which is the point. [[400]] A model cannot be prompted out of a control "
            "that lives outside the model."
        ),
    ),
    Beat(
        image="ui-travel-03-booking-gate.png",
        title="Nothing is booked until somebody says so",
        sub="The agent stops, states the total, and waits.",
        focus=(0.26, 0.60, 1.30),
        chapter="Safety",
        say=(
            "And this is what that looks like to a user. [[400]] The agent stops. It "
            "states what it is about to do and what it will cost, [[300]] and it waits "
            "for an explicit yes. [[500]] One of the two buttons is not yet."
        ),
    ),
    Beat(
        image="ui-travel-04-booked.png",
        title="Then, and only then, it acts",
        sub="A durable booking record with its own id — flagged simulated.",
        focus=(0.26, 0.55, 1.26),
        chapter="Safety",
        say=(
            "Then, and only then, it acts. [[400]] The booking is written as a durable "
            "record with its own id. [[400]] And every record either path writes carries "
            "a simulated flag, because no real money moves anywhere in this system."
        ),
    ),
    Beat(
        diagram="05-data-and-memory.png",
        title="Six containers, and not one of them is a transcript",
        sub="The event log records what the agent did, not what was said.",
        chapter="Data",
        say=(
            "State lives in a Cosmos database of its own, partitioned by traveller. "
            "[[400]] Six containers — and here is a decision worth pausing on. "
            "[[400]] None of them is a transcript. [[500]] The system does not store "
            "what was said. The event log records what the agent did. [[400]] That is a "
            "retention decision, and it has a consequence that took a while to "
            "appreciate: [[300]] the evaluation judge scores traces, not conversations."
        ),
    ),
    Beat(
        diagram="07-observability.png",
        title="Telemetry that can tell two agents apart",
        sub="One shared component; the isolation is in the service name.",
        chapter="Observability",
        say=(
            "Both solutions share one Application Insights component, which means the "
            "isolation has to live in the telemetry rather than in the infrastructure. "
            "[[400]] Traces follow the OpenTelemetry semantic conventions for generative "
            "A-I, and the two applications are told apart by service name, which surfaces "
            "as cloud role name in a query. [[400]] Every span additionally carries the "
            "solution, the agent, the environment, the prompt variant, the session and "
            "the turn."
        ),
    ),
    Beat(
        card=True,
        kicker="THE MOST EXPENSIVE BUG IN THE BUILD",
        title="A missing span looks exactly like a stage that did not run",
        sub="Eight lifecycle stage names were declared. Five were emitted.",
        lines=[
            "tool_selection  ·  memory  ·  transaction",
            "constants, documented, drawn in the diagram — never attached to a span",
        ],
        chapter="Observability",
        say=(
            "And that is where the quietly expensive bug lived. [[500]] The code declared "
            "eight lifecycle stage names, and emitted five. [[400]] Tool selection, "
            "memory and transaction existed as constants, appeared in the documentation, "
            "were drawn in the lifecycle diagram, [[300]] and were never attached to a "
            "span. [[500]] Nobody noticed, because a missing span looks exactly like a "
            "stage that did not run. [[400]] An operator building a dashboard gets five "
            "rows, five rows render, and nothing anywhere says the lifecycle has a hole "
            "in it."
        ),
    ),
    Beat(
        image="ui-travel-05-feedback.png",
        title="A thumbs-up writes an annotation on the trace",
        sub="Rating, comment, prompt variant, and the tool sequence that earned it.",
        focus=(0.26, 0.62, 1.30),
        chapter="Feedback",
        say=(
            "A thumbs up or down writes an annotation against that turn's trace id. "
            "[[400]] The rating, an optional comment, the prompt variant in force, and "
            "the tool sequence the turn actually executed — all attached to the "
            "execution that earned it, rather than sitting in a second table somebody "
            "has to join later. [[500]] Every container in this system has a time-to-"
            "live except this one. [[400]] Traces can be replayed and evaluation runs "
            "can be repeated, [[300]] but a human's judgement about a specific answer at "
            "a specific moment cannot be recovered once it expires."
        ),
    ),
    Beat(
        diagram="08-evaluation-and-lifecycle.png",
        title="Build, run, observe, evaluate — then do it again",
        sub="The optimization axis is a prompt file, and the harness diffs the two arms.",
        chapter="Evaluation",
        say=(
            "Which brings us to the loop the whole thing exists to run. [[400]] Build, "
            "run, observe, evaluate, understand, optimize, measure, improve. [[500]] "
            "The optimization axis here is a prompt file. A variable selects between a "
            "baseline and an optimized prompt, the harness runs the same sixteen-case "
            "dataset through both arms against the same live model, and a comparison "
            "script diffs them. [[400]] The optimized prompt tells the agent to build "
            "and price an itinerary rather than describe one."
        ),
    ),
    Beat(
        card=True,
        kicker="BASELINE VERSUS OPTIMIZED",
        title="The effect is large and real",
        sub="Same dataset, same live model, same code — one prompt file changed.",
        table=[
            ("dimension", "baseline", "optimized", "change"),
            ("task_success", "6.2%", "18.8%", "+12.6 pp"),
            ("tool_selection", "41.4%", "86.2%", "+44.8 pp"),
            ("transaction_completion", "28.0%", "96.0%", "+68.0 pp"),
            ("completeness", "15.4%", "46.2%", "+30.8 pp"),
            ("groundedness", "100.0%", "94.1%", "−5.9 pp"),
        ],
        chapter="Evaluation",
        say=(
            "And the effect is large and real. [[400]] Task success roughly tripled. "
            "Tool selection went from forty-one percent to eighty-six. [[400]] "
            "Transaction completion went from twenty-eight percent to ninety-six — "
            "a sixty-eight point improvement. [[500]] Zero cases regressed, and the tool "
            "ledger moved from thirty-one calls to a hundred and twenty-one. [[400]] The "
            "baseline agent was, in the main, talking about travel. [[300]] The optimized "
            "agent books it. [[600]] But look at the last row."
        ),
    ),
    Beat(
        card=True,
        kicker="AND IT COSTS FOUR TIMES AS MUCH",
        title="Publish the cost next to the win",
        sub="A prompt change that quadruples spend is a business decision wearing an engineering costume.",
        table=[
            ("measure", "baseline", "optimized", "change"),
            ("prompt tokens", "219,221", "1,011,936", "+362%"),
            ("estimated cost", "$0.3395", "$1.4019", "+313%"),
            ("p50 latency", "4,880 ms", "7,924 ms", "+62%"),
            ("p95 latency", "13,404 ms", "24,326 ms", "+82%"),
        ],
        chapter="Evaluation",
        say=(
            "Before that last row, though — the bill. [[500]] Prompt tokens went up "
            "three hundred and sixty-two percent. Estimated cost went from thirty-four "
            "cents to a dollar forty. [[400]] A four-fold inference bill for a threefold "
            "task success rate is a defensible trade for a concierge that completes "
            "bookings, [[300]] and an indefensible one for a product that only needs to "
            "answer questions. [[500]] The number is published next to the win so that "
            "the trade is made, rather than inherited."
        ),
    ),
    Beat(
        card=True,
        kicker="THE FINDING THAT CHANGED HOW WE READ EVERY TABLE",
        title="A reply that cites nothing passes a grounding check trivially",
        sub="Groundedness did not fall. An absence became a measurement.",
        table=[
            ("", "baseline", "optimized"),
            ("offer ids cited", "4", "92"),
            ("prices cited", "3", "80"),
            ("turns with nothing to verify", "33 of 34", "22 of 34"),
        ],
        chapter="Evaluation",
        say=(
            "Now back to that row that went the wrong way. [[400]] Groundedness fell "
            "five point nine points. Read plainly, the optimized agent hallucinates more. "
            "[[600]] It is the exact opposite. [[500]] The grounding check passes when "
            "every offer id and every price in a reply traces back to a tool result. "
            "[[400]] Which means a reply that cites nothing passes it trivially. [[500]] "
            "The baseline's perfect hundred percent is seven verifiable claims across "
            "thirty-four turns. [[400]] The optimized arm's ninety-four percent is "
            "measured over a hundred and seventy-two. [[500]] The delta is not accuracy "
            "falling. [[300]] It is an absence becoming a measurement."
        ),
    ),
    Beat(
        card=True,
        kicker="THE RULE THAT CAME OUT OF IT",
        title="Print the denominator",
        sub="A rate whose denominator of evidence is invisible can move for reasons that have nothing to do with quality.",
        lines=[
            "In Shopping the same fact showed up as no delta at all:",
            "both arms scored groundedness 100.0% (28/28).",
            "One arm had made 11 checkable claims. The other had made 68.",
        ],
        chapter="Evaluation",
        say=(
            "And the Shopping case is sharper still, because there the scores were "
            "equal. [[400]] Both arms reported a hundred percent groundedness. The "
            "comparison printed an equals sign. [[500]] One arm had made eleven "
            "checkable claims, and the other had made sixty-eight. [[600]] Two runs that "
            "were not remotely equally verified were reported as identical, and nothing "
            "in the artefact said so. [[500]] So every rate in this project now prints "
            "its base. [[400]] It is a small change to a report format, and it is the "
            "single highest leverage thing in the entire evaluation stack."
        ),
    ),
    Beat(
        card=True,
        kicker="ONE A/B IS NOT A RESULT",
        title="±7 pp of run-to-run noise on a 16-case dataset",
        sub="Same prompt, same dataset, same code — two different headline numbers.",
        table=[
            ("", "run 4", "run 5"),
            ("task_success, optimized arm", "25.0% (4/16)", "18.8% (3/16)"),
        ],
        chapter="Evaluation",
        say=(
            "One more caution, and it applies to anybody reporting an A/B. [[500]] Two "
            "runs used the same prompt, the same dataset and the same code. [[400]] Two "
            "cases passed in one and failed in the other with nothing changed between "
            "them. [[500]] That is roughly plus or minus seven points of run-to-run "
            "noise on a sixteen-case dataset — the same order of magnitude as most "
            "improvements anyone would want to claim. [[500]] If you are reporting a "
            "five point gain on a small dataset, you are reporting noise. [[400]] "
            "Publish the variance alongside the delta, or do not publish the delta."
        ),
    ),
    Beat(
        image="ui-travel-06-kpis.png",
        title="Business KPIs, computed from the same runs",
        sub="The traces that prove the agent worked are what the KPI panel counts.",
        focus=(0.5, 0.5, 1.10),
        chapter="Business",
        say=(
            "The business metrics come off the same runs. [[400]] The traces that prove "
            "the agent worked are what the K-P-I panel counts — there is no second "
            "pipeline that could disagree with the first. [[400]] And they are labelled "
            "simulated wherever they appear, because the transactions underneath them "
            "are."
        ),
    ),
    Beat(
        diagram="06-security-identity.png",
        title="Identity-first, least privilege, no secrets in code",
        sub="Managed identity and DefaultAzureCredential; roles granted narrowly.",
        chapter="Security",
        say=(
            "On security. [[400]] There are no keys in the application. Identity is "
            "managed identity in Azure and default Azure credential locally, roles are "
            "granted narrowly rather than at subscription scope, [[300]] and the one "
            "piece of secret material in the whole system is a telemetry connection "
            "string. [[500]] Tool authorization is enforced by tier, untrusted text is "
            "scanned before it can reach the model, and every state-changing action goes "
            "through the gate you saw earlier."
        ),
    ),
    Beat(
        diagram="03b-degradation-and-containment.png",
        title="What happens when something is down",
        sub="Degrade visibly rather than fail silently.",
        chapter="Operations",
        say=(
            "And when something is down, the system degrades visibly rather than failing "
            "silently. [[400]] A model that is unavailable falls back. A store that is "
            "unreachable is reported on the health endpoint rather than being papered "
            "over. [[400]] The principle throughout is that a capability the system does "
            "not have should never be something it claims to have."
        ),
    ),
    Beat(
        card=True,
        kicker="WHAT IS REAL AND WHAT IS NOT",
        title="The honest state of the project",
        sub="Stating it is cheaper than being asked about it.",
        lines=[
            "The agents run. The tools execute. The gates work. The telemetry emits.",
            "Every number shown came from a stored evaluation run artefact.",
            "All commerce is simulated — no payment, no inventory, no supplier.",
            "Neither solution's compute has been deployed — the manifests are dry-run.",
            "The skills, toolboxes and memory stores are real objects in Foundry.",
        ],
        chapter="Honesty",
        pad_after=1.4,
        say=(
            "In the interest of applying that rule to this film. [[500]] The agents run. "
            "The tools execute. The two-step gates work. The telemetry emits. The "
            "evaluation harness and the A/B comparison were executed live against a real "
            "model deployment, and every number you have seen came from a stored run "
            "artefact. [[500]] All commerce is simulated. [[400]] And neither solution's "
            "compute has been deployed — the manifests, the infrastructure template and "
            "the role-grant script are written, checked and dry-run, and no image has "
            "been built. [[500]] The platform half is a different claim, and worth "
            "separating: the eight skills, the two toolboxes and the two memory stores "
            "are real objects in a real Foundry project, and everything said about them "
            "here was said after connecting to them and running a turn. [[500]] Where "
            "this film said something works, it means it was executed and observed."
        ),
    ),
    Beat(
        card=True,
        kicker="THE LOOP THE WHOLE THING EXISTS TO RUN",
        title="Build → Run → Observe → Evaluate",
        sub="→ Understand → Optimize → Measure → Improve",
        lines=[DISCLAIMER_LONG],
        chapter="Close",
        pad_after=2.2,
        say=(
            "Build, run, observe, evaluate, understand, optimize, measure, improve. "
            "[[500]] Written down it is a truism. [[400]] Executed against a real agent, "
            "it produces results that need reading carefully — and that, far more "
            "than getting the agent to work, was the interesting part."
        ),
    ),
]


# ---------------------------------------------------------------------------------
# Shopping Concierge
# ---------------------------------------------------------------------------------

SHOPPING: list[Beat] = [
    Beat(
        card=True,
        kicker="MICROSOFT FOUNDRY",
        title="Shopping Concierge",
        sub="From a loose requirement to a cart somebody can actually check out.",
        lines=["24 in-image tools + a Foundry toolbox  ·  a priced, confirmable order  ·  every step measured"],
        chapter="Introduction",
        pad_before=1.0,
        say=(
            "This is the Shopping Concierge. [[300]] An agent built on Microsoft Foundry "
            "that takes a loosely stated requirement and turns it into a cart somebody "
            "can actually check out. [[500]] Twenty-four tools inside the container "
            "image, its own Foundry toolbox, skills and memory store beside them, the "
            "same two-step "
            "confirmation gate, [[300]] and one property the Travel agent does not have: "
            "it reads text that an attacker could have written. [[500]] Everything here "
            "is simulated. No merchant is contacted, and no payment is taken."
        ),
    ),
    Beat(
        card=True,
        kicker="THE PROBLEM",
        title="Three constraints, and two of them aren’t on any spec sheet",
        sub="“A laptop under $1,200 that can handle video editing and lasts a working day.”",
        chapter="The problem",
        say=(
            "A laptop under twelve hundred dollars that can handle video editing and "
            "lasts a working day on battery. [[500]] That is three constraints, and two "
            "of them are not printed on any spec sheet. [[400]] Answering it properly "
            "means reading the specifications, then reading what people who own the thing "
            "say about the battery, [[300]] then noticing that the cheaper configuration "
            "reaches that price by removing the exact component the first constraint "
            "needed. [[500]] Retail search is built to show you products. [[400]] It is "
            "not built to answer why is this one better for me than that one, because "
            "that answer is different for every person who asks it."
        ),
    ),
    Beat(
        diagram="12-flow-shopping.png",
        title="The request path",
        sub="Same shape as Travel — and one box that changes the threat model.",
        chapter="Architecture",
        say=(
            "The shape is the same as the Travel agent. [[400]] A React single-page app, "
            "a FastAPI backend that builds the concierge once at start-up, a model from a "
            "Foundry project with two tool surfaces bound to it — twenty-four tools in "
            "this image and its own versioned toolbox over MCP — Cosmos for durable "
            "state and Application Insights for spans. [[500]] Same codebase, same gate, "
            "same tool tiers, separate Foundry objects end to end. [[400]] The difference "
            "is a corpus a stranger can write into. [[400]] Which is why the one web "
            "tool that fetches a page is the one this toolbox does not expose."
        ),
    ),
    Beat(
        diagram="04-tool-orchestration.png",
        title="The offer cache, unchanged, in a second domain",
        sub="The tool resolves an id — no figure the model produced is ever used as money.",
        chapter="Architecture",
        say=(
            "The strongest piece of evidence in this whole project that a design decision "
            "is worth copying is this one. [[500]] Price authority lives in an offer "
            "cache. A search tool writes every price it returned, keyed by id, and the "
            "pricing code later resolves those ids. [[400]] No figure the model produced "
            "is ever used as money. [[500]] That was designed for Travel's flights and "
            "hotels, [[300]] and it needed no adaptation at all to total a shopping cart."
        ),
    ),
    Beat(
        image="ui-shopping-01-start.png",
        title="A different domain, the same shape of problem",
        sub="Stated loosely, multi-step, and the steps depend on each other.",
        focus=(0.26, 0.72, 1.13),
        chapter="Walkthrough",
        say=(
            "So let us run it. [[400]] The goal is stated loosely, the work is "
            "multi-step, and the steps depend on each other. [[300]] That combination is "
            "what a filter sidebar and a ranked list of results both handle badly."
        ),
    ),
    Beat(
        image="ui-shopping-02-recommendation.png",
        title="One tool call, five candidates, ranked",
        sub="Price, rating, review count and ship time — ranked, not just listed.",
        focus=(0.30, 0.42, 1.28),
        chapter="Walkthrough",
        say=(
            "One tool call returns five candidates, each with a price, a rating, a review "
            "count and a ship time. [[400]] Ranked, not merely listed — and ranked "
            "against the constraints that were actually stated, rather than against a "
            "popularity score."
        ),
    ),
    Beat(
        image="ui-shopping-02-recommendation.png",
        title="Retrieval is grounded and visible",
        sub="Every SKU in the reply is a row in the results panel.",
        focus=(0.455, 0.50, 1.30),
        chapter="Walkthrough",
        say=(
            "And the retrieval is both grounded and visible. [[400]] Every S-K-U in the "
            "reply is a row in the results panel beside it. [[400]] Nothing is cited that "
            "a tool did not return, and you can check that by eye on this screen rather "
            "than having to trust it."
        ),
    ),
    Beat(
        card=True,
        kicker="THE DISTINGUISHING WORK",
        title="A ranked list is easy. Explaining the tradeoff is not.",
        sub="“This one, because you said battery life matters more than weight — and it costs $180 more for four hours.”",
        chapter="Walkthrough",
        say=(
            "A ranked list is easy. [[500]] This one, because you said battery life "
            "matters more than weight, and it costs a hundred and eighty dollars more for "
            "four hours — [[300]] that is hard. [[400]] It requires the constraints "
            "to be held as structured data, and the comparison to be grounded in "
            "retrieved fields rather than in the model's recollection of laptops."
        ),
    ),
    Beat(
        card=True,
        kicker="THE ASYMMETRY THAT CHANGES THE THREAT MODEL",
        title="Every review body is untrusted input",
        sub="Third-party text flowing into a model that can call tools.",
        lines=[
            "Indirect prompt injection, in its textbook form.",
            "Every review body is scanned before it can reach the model —",
            "in front of the model, not instead of anything else.",
        ],
        chapter="Security",
        say=(
            "And here is the one real asymmetry between the two agents. [[500]] Product "
            "reviews come from third parties. [[400]] Which makes every review body "
            "untrusted input flowing into a model that can call tools — indirect "
            "prompt injection, in its textbook form. [[500]] Every review body is scanned "
            "before it can reach the model. [[400]] The platform has its own layer for "
            "this in Prompt Shields, and the guidance worth internalising from that page "
            "is that no single control is sufficient. [[300]] Which is why the scan here "
            "sits in front of the model, rather than instead of anything."
        ),
    ),
    Beat(
        image="ui-shopping-03-cart.png",
        title="The cart is state the agent maintains",
        sub="Add, update, remove — through tools that write.",
        focus=(0.68, 0.45, 1.30),
        chapter="Walkthrough",
        say=(
            "The cart is Shopping's durable object. [[400]] Add, update, remove — "
            "all of it through tools that write, so the basket survives the conversation "
            "rather than being rebuilt from the last message."
        ),
    ),
    Beat(
        image="ui-shopping-04-checkout-gate.png",
        title="The same gate, the other domain",
        sub="“Nothing has been ordered yet.” Order total $303.75 — and one of the buttons is Not yet.",
        focus=(0.26, 0.64, 1.30),
        chapter="Safety",
        say=(
            "Same gate, other domain. [[400]] Nothing has been ordered yet. The order "
            "total is stated, and one of the two buttons is not yet. [[500]] There is one "
            "affordance here that Travel does not have. [[400]] A checkout can be "
            "cancelled — because a half-finished cart is a normal state for a "
            "shopper, [[300]] and a half-finished booking is not."
        ),
    ),
    Beat(
        image="ui-shopping-04-checkout-gate.png",
        title="And the gate is in the telemetry too",
        sub="request_checkout returns “prepared an order, awaiting confirmation”.",
        focus=(0.87, 0.78, 1.34),
        chapter="Safety",
        say=(
            "And the gate is in the telemetry, not only in the interface. [[400]] Request "
            "checkout returns, prepared an order, awaiting confirmation. [[500]] A held "
            "transaction is an event. [[300]] It is not a silence that somebody has to "
            "infer from the absence of an order."
        ),
    ),
    Beat(
        image="ui-shopping-05-ordered.png",
        title="Confirmed, priced, and written down",
        sub="An order summary with its own id — simulated checkout, no payment taken.",
        focus=(0.26, 0.50, 1.26),
        chapter="Safety",
        say=(
            "Confirmed, priced, and written down as an order summary with its own id. "
            "[[400]] Simulated checkout. No merchant contacted, and no payment taken."
        ),
    ),
    Beat(
        diagram="05-data-and-memory.png",
        title="A separate database, in a shared account",
        sub="Shared platform, separate application objects.",
        chapter="Data",
        say=(
            "Shopping's state lives in a Cosmos database of its own, inside the same "
            "account Travel uses. [[500]] That is the pattern throughout: shared "
            "platform, separate application objects. [[400]] Same Cosmos account, a "
            "database each. Same Foundry project, an agent each. Same Application "
            "Insights component, a service name each. [[400]] And as with Travel, six "
            "containers, none of which is a transcript."
        ),
    ),
    Beat(
        diagram="07-observability.png",
        title="Telemetry that can tell two agents apart",
        sub="cloud_RoleName is the only field that separates them.",
        chapter="Observability",
        say=(
            "Which makes the telemetry the thing that keeps them apart. [[400]] The "
            "service name surfaces as cloud role name, and it distinguishes not only the "
            "two solutions but the A-P-I container from the agent container — two "
            "different images running two different processes. [[400]] Collapsing those "
            "onto one name would make an agent-side latency regression indistinguishable "
            "from an A-P-I-side one."
        ),
    ),
    Beat(
        image="ui-shopping-06-feedback.png",
        title="Feedback closes the loop here as well",
        sub="Same annotation shape, same trace id, different solution.",
        focus=(0.26, 0.60, 1.30),
        chapter="Feedback",
        say=(
            "Feedback closes the loop here as well. [[400]] The same annotation shape, "
            "against the same kind of trace id, in a different solution — which is "
            "exactly how the two stay distinguishable while sharing one workspace. "
            "[[500]] And feedback text is itself treated as untrusted input and scanned "
            "before it goes anywhere near a model, [[300]] for the obvious reason."
        ),
    ),
    Beat(
        diagram="08-evaluation-and-lifecycle.png",
        title="The same loop, the same harness",
        sub="Task success, tool selection, groundedness, transaction completion, cost.",
        chapter="Evaluation",
        say=(
            "Shopping runs the same loop and the same harness. [[400]] Task success, "
            "intent understanding, groundedness, relevance, completeness, tool selection, "
            "transaction completion, latency, tokens, cost and policy behaviour — "
            "scored across happy paths, ambiguous input, conflicting constraints, tool "
            "failures, unavailable inventory and adversarial cases."
        ),
    ),
    Beat(
        card=True,
        kicker="THE FINDING, IN ITS SHARPER FORM",
        title="Both arms scored 100%. The comparison printed “=”.",
        sub="One arm had made 11 checkable claims. The other had made 68.",
        table=[
            ("", "baseline", "optimized"),
            ("groundedness", "100.0% (28/28)", "100.0% (28/28)"),
            ("checkable claims behind it", "11", "68"),
        ],
        chapter="Evaluation",
        say=(
            "And this is where the project's central finding showed up in its sharper "
            "form. [[500]] In Travel, groundedness appeared to fall, and the fall was an "
            "artefact of the baseline having almost nothing to check. [[400]] Here, the "
            "scores were equal. [[400]] Both arms reported a hundred percent. The "
            "comparison printed an equals sign. [[600]] One arm had made eleven checkable "
            "claims. The other had made sixty-eight. [[600]] Two runs that were not "
            "remotely equally verified were reported as identical, and nothing in the "
            "artefact said so."
        ),
    ),
    Beat(
        card=True,
        kicker="AND THE HARNESS WAS THROWING THE EVIDENCE AWAY",
        title="It had been computing the counts all along",
        sub="The grounding helper never passed them through, so the aggregate had nothing to sum.",
        lines=[
            "Fixed — and two tests now pin it:",
            "one that the counts survive the trip into the check,",
            "one that a real run weighed a non-zero number of claims.",
        ],
        chapter="Evaluation",
        say=(
            "Shopping's harness, it turned out, had been computing the identical evidence "
            "and throwing it away. [[400]] The grounding helper never passed its counts "
            "through, so the aggregate had nothing to sum. [[500]] That is fixed, and two "
            "tests now pin it: [[300]] one that the counts survive the trip into the "
            "check, and one that a real run weighed a non-zero number of claims. [[500]] "
            "Every rate in this project now prints its base."
        ),
    ),
    Beat(
        card=True,
        kicker="WHAT A REVIEW OF THE ARCHITECTURE FOUND",
        title="Thirteen fabricated objects belonged to a different application",
        sub="Not invented. Copied — unconsciously — from the app next door in the same repository.",
        lines=[
            "An automated check walks every identifier in every diagram",
            "and asserts it exists in the source. It found fabrications in",
            "thirteen of the fifteen views that existed when it first ran.",
        ],
        chapter="Review",
        say=(
            "One last finding, and it is the most transferable one here. [[500]] An "
            "automated check walks every identifier in every architecture diagram and "
            "asserts it exists in the source. It found fabricated objects in thirteen of "
            "the fifteen views that existed when it first ran. [[500]] Twenty-seven of "
            "those objects had no code behind them at all. The obvious reading is that "
            "the design ran ahead of the implementation. [[400]] That reading was wrong, "
            "and the truth is worse. [[600]] Thirteen of the twenty-seven exist — in "
            "the other application in the same repository. [[500]] I did not copy its "
            "code. I copied its architecture, unconsciously, into diagrams describing a "
            "system that does not work that way. [[500]] And no tool catches that. A "
            "checker that asks does this name exist in the code will happily approve a "
            "redrawn box if you invent one that exists somewhere. [[300]] It cannot ask "
            "whether the object should be there at all."
        ),
    ),
    Beat(
        image="ui-shopping-07-kpis.png",
        title="Two agents, two KPI sets, one platform",
        sub="Shared project, database account and telemetry workspace — separate everything else.",
        focus=(0.5, 0.5, 1.10),
        chapter="Business",
        say=(
            "Two agents, two K-P-I sets, one platform. [[400]] A shared Foundry project, "
            "a shared database account and a shared telemetry workspace — with "
            "separate agents, separate databases, separate indexes and separate telemetry "
            "identity. [[400]] And every figure on this panel is labelled simulated, "
            "because the transactions underneath it are."
        ),
    ),
    Beat(
        diagram="09-deployment.png",
        title="Independently deployable, and not yet deployed",
        sub="Written, checked, dry-run — and honest about which of those it is.",
        chapter="Operations",
        pad_after=1.4,
        say=(
            "Each solution is independently deployable and does not require the other "
            "application at runtime. [[500]] The deployment manifests, the infrastructure "
            "template and the role-grant script are written, checked and dry-run. [[400]] "
            "And neither solution's compute has been deployed: no image built, no "
            "container provisioned, no role assigned. [[400]] What does exist in Azure "
            "is the platform half — the skills, the toolboxes and the memory stores, "
            "created by this work and used in a live turn. [[500]] That gap is the "
            "honest state of the project, and stating it is cheaper than being asked "
            "about it."
        ),
    ),
    Beat(
        card=True,
        kicker="WHAT I WOULD TELL SOMEONE STARTING THIS",
        title="Seven things",
        sub="",
        lines=[
            "1  print the denominator — every rate, every time",
            "2  decide where prices come from before you write a tool",
            "3  two-step any action that commits",
            "4  assume the retrieval corpus is hostile",
            "5  test that your diagrams match your code, mechanically",
            "6  publish the cost next to the win",
            "7  never let a stage name exist without a span behind it",
        ],
        chapter="Close",
        pad_after=2.2,
        say=(
            "Seven things, if you are starting something like this. [[400]] Print the "
            "denominator, every rate, every time. [[300]] Decide where prices come from "
            "before you write a tool. [[300]] Two-step any action that commits. [[300]] "
            "Assume the retrieval corpus is hostile if anyone outside your team can write "
            "to it. [[300]] Test that your diagrams match your code, mechanically, in C-I. "
            "[[300]] Publish the cost next to the win. [[300]] And never let a stage name "
            "exist without a span behind it. [[600]] Build, run, observe, evaluate, "
            "understand, optimize, measure, improve."
        ),
    ),
]


SCRIPTS: dict[str, list[Beat]] = {"travel": TRAVEL, "shopping": SHOPPING}
