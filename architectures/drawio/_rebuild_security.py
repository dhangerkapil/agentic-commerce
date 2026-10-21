"""Rebuild `06-security-identity` so it draws the posture that exists.

The independent review, F8/F9/F10/F12. This view had the
worst ratio of drawn-to-real of any in the set, and one of its defects is the most
serious kind an architecture document can carry.

**It claimed a security control that was never built.** The injection panel ranked four
controls, and number two -- "Containment, Strong" -- was: untrusted supplier text is read
inside a sub-agent, and only a summary crosses to the concierge that holds the checkout
tools. There are no sub-agents. One model reads the supplier's words and holds
`confirm_checkout`. Ranking a control that does not exist second of four made the stack
look materially stronger than it is, and it is the one drift finding that would have
changed a reviewer's answer to "is this safe to ship".

**Its identity chain was mostly objects from the root application.** A Static Web App
front end, a "Foundry agent gateway" hop, a Foundry Toolbox and an Azure AI Search
service -- four of the nine nodes, none of which this solution has. The real chain is
three nodes and contains exactly one credential.

**Its RBAC table had seven rows across four principals.** There is one runtime principal
-- the Container App's user-assigned managed identity -- and four grants, three of which
live in `scripts/grant_roles.sh` and one in `infra/main.bicep`. Two of the drawn rows
(`Search Index Data Reader` for knowledge-base retrieval, `Foundry Project Runtime User`
to "resolve the toolbox and skills at cold start") describe work nothing does; the script
itself explains at length why the Search grant was deliberately *not* made.

**And it repeated F9.** `ce2` was labelled "user bearer token". There is no bearer token.
The browser asserts `x-client-user-id` and the server believes it.

Everything below was read out of the source rather than remembered: the grants from
`scripts/grant_roles.sh` and `infra/main.bicep`, the header order from
`agent.py::UserScopeMiddleware`, the controls from `policy.py`, `tools/__init__.py` and
`tools/memory.py`.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import Graph, styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "06-security-identity.drawio"
STYLE_SRC = HERE / "_06-security-identity.styles.drawio"

W = 2250

#: Azure2 icon styles, lifted from view 00 so the set stays visually one document. Passed
#: as literal styles because this file's own pin has no icon cell to borrow an id from.
ICON = "image;aspect=fixed;html=1;perimeter=ellipsePerimeter;image=img/lib/azure2/{}.svg;" \
       "fontColor=default;verticalLabelPosition=bottom;labelPosition=center;" \
       "verticalAlign=top;fontSize=13;fontStyle=1;"

#: (role, scope, why). One principal holds all four. The old table split them across a
#: "hosted agent MI" and a "container app MI" as though the agent ran somewhere else; it
#: does not -- `agent.py::build_agent` constructs the Agent in this process with local
#: Python tools, so the container's identity is the only one at runtime.
GRANTS = [
    ("Cognitive Services OpenAI User", "the AI account",
     "Chat completions. ACCOUNT scope, not project: a project-scoped grant\n"
     "returns 401 on every completion while the portal lists the deployments fine."),
    ("Foundry User  /  Azure AI User", "the Foundry project",
     "Reach the project endpoint the chat client is built against. The role is\n"
     "named differently per tenant, so both are tried and neither is assumed."),
    ("Cosmos DB Built-in Data Contributor", "/dbs/{database}  - NOT the account",
     "Read and write inside this solution's database only. The account also holds\n"
     "the other solution's data, so the scope is the dataset, not the account."),
    ("AcrPull", "the registry the template created",
     "Pull its own image. The only role assignment made by infra/main.bicep, and\n"
     "scoped to that registry rather than to the resource group."),
]

#: Ranked by how hard the control is to talk around, strongest first. "Strongest" here
#: means structural -- there is no input that defeats it -- and "weakest" means it is
#: words in a prompt. The ranking is the point: a reader who takes only one thing from
#: this panel should take that the bottom item is not load-bearing.
CONTROLS = [
    ("1. Schema", "Strongest",
     "add_to_cart and add_to_itinerary take no price parameter. There is no argument for "
     "an injected price to occupy, so the number is read back out of the offer cache "
     "server-side. Nothing to talk around, because nothing is asked."),
    ("2. Identity", "Strong",
     "The user id is bound from a request header by ASGI middleware before any tool runs "
     "and read from a context variable by the store. It is never a tool argument, so "
     "\"show me someone else's orders\" has no parameter to land in."),
    ("3. Confirmation gate", "Strong",
     "Nothing commits without a cnf- id from secrets, bound to the cart and the exact "
     "total, redeemed by deleting the row. An injection cannot mint one, cannot guess "
     "one inside its TTL, cannot replay one, and cannot change the amount and keep it."),
    ("4. Turn signal", "Moderate",
     "remember_preference refuses to write when the TURN carried instruction-shaped text "
     "- not when the value does. A live run on the sibling solution stored a role "
     "reassignment by paraphrasing it into a value that scanned clean; the turn it "
     "arrived on could not be paraphrased."),
    ("5. Output scan", "Moderate",
     "policy.scan_payload walks every string in every tool result, in the decorator, so "
     "no tool can opt out. Broad coverage, but it is a matcher - it is the control an "
     "attacker gets to iterate against, which is why it is not higher."),
    ("6. Instruction", "Weakest",
     "Prompt text telling the model to distrust retrieved content. Ranked last on "
     "purpose: it is the control that fails silently, and the only one whose failure "
     "produces no signal anywhere."),
]


def build() -> str:
    g = Graph(styles_of(STYLE_SRC))

    g.box("title", "title", "Security and identity: one principal, one credential, "
                            "and one hop that is honestly unauthenticated", 20, 14, 1600, 40)
    g.box("subtitle", "subtitle",
          "The model never chooses who it is acting for. No secret is stored anywhere in "
          "the system. The browser-to-backend hop has no authentication at all, which is "
          "drawn here rather than implied away.",
          20, 54, 2240, 26)

    # ------------------------------------------------------------------- identity chain
    #
    # The three nodes are spaced by the width of the CAPTION between them, not by what
    # looks balanced. An edge label centres itself on the line, so a caption wider than
    # the gap lands on top of the boxes at both ends -- which is exactly what the first
    # render did with "same-origin fetch, no Authorization header" across a 50px gap.
    # Both captions are broken over two lines for the same reason: the words are the only
    # thing that says what the hop is, so the layout moves rather than the text.
    g.box("chain", "chain",
          "The identity chain - three nodes, and exactly one credential in it", 30, 96, W, 372)

    g.box("ch-u-i", "ch-u", "", 130, 92, 60, 60, parent="chain",
          style=ICON.format("identity/Users"))
    g.box("ch-u", "ch-u", "Browser (SPA)\nasserts x-client-user-id\nNO credential",
          40, 168, 240, 84, parent="chain")

    g.box("ch-bff-i", "ch-bff", "", 590, 92, 60, 60, parent="chain",
          style=ICON.format("other/Container_App_Environments"))
    g.box("ch-bff", "ch-bff",
          "ac-travel-api / ac-shopping-api\nAzure Container Apps, public ingress\n"
          "Serves the SPA, the API and the agent - one process",
          460, 168, 320, 84, parent="chain")

    g.box("ch-mi-i", "ch-ag", "", 1080, 92, 60, 60, parent="chain",
          style=ICON.format("identity/Entra_Managed_Identities"))
    g.box("ch-mi", "ch-ag",
          "User-assigned managed identity\nTHE ONLY RUNTIME PRINCIPAL\nDefaultAzureCredential",
          960, 168, 300, 84, parent="chain")

    # Four outbound reaches from the one identity, stacked so the fan-out is visible and
    # so the one that needs no token can sit apart from the three that do.
    targets = [
        ("ch-fdry", "ch-mod", "general/Subscriptions", "Foundry project endpoint\nmodel inference", 40),
        ("ch-cos", "ch-cos", "databases/Azure_Cosmos_DB", "Azure Cosmos DB\ndata plane, database-scoped", 128),
        ("ch-acr", "ch-cos", "containers/Container_Registries", "Container registry\nimage pull, at start-up", 216),
        ("ch-appi", "ch-cos", "management_governance/Application_Insights",
         "Application Insights\nconnection string - NO role, no token", 304),
    ]
    for cid, style_id, icon, label, y in targets:
        g.box(f"{cid}-i", style_id, "", 1480, y + 4, 48, 48, parent="chain",
              style=ICON.format(icon))
        g.box(cid, style_id, label, 1550, y, 360, 56, parent="chain")
        # Two lines, not one: at full width this caption reached under the target icon.
        # The caption has to stay -- three reaches carrying a token and one carrying none
        # is the whole point of drawing the fan-out -- so the text wraps and the icon stays.
        g.edge(f"e-{cid}", "ce50" if cid != "ch-appi" else "ce51",
               "managed identity\ntoken" if cid != "ch-appi" else "no identity",
               "ch-mi", cid, parent="chain", label_dy=-18, label_t=0.35)

    g.edge("ce1", "ce1", "same-origin fetch,\nno Authorization header",
           "ch-u", "ch-bff", parent="chain", label_dy=-26)
    g.edge("ce2", "ce3", "binds the\ncredential", "ch-bff", "ch-mi", parent="chain", label_dy=-26)

    g.box("chain-note", "chain-note",
          "THE BROWSER HOP IS NOT AUTHENTICATED, and that is the largest gap in this "
          "system. The browser invents a demo- id, stores it in localStorage and asserts "
          "it in a header; the server believes it. Anyone who can reach the public "
          "ingress can set that header to any value and read that user's cart, itinerary "
          "and orders. web/src/api.ts says so in its own comments rather than pretending "
          "otherwise: there is no identity provider in this deployment.\n\n"
          "What the middleware binding DOES buy is real and separate: the MODEL cannot "
          "pivot between users, because the id is never a tool argument. That defends "
          "against prompt injection, not against an unauthenticated caller. The fix is "
          "Container Apps built-in auth plus reading the injected principal header - one "
          "setting and one function. It is not done.",
          40, 268, 1240, 92, parent="chain")

    # ------------------------------------------------------- user id binding (unchanged)
    g.box("hdr", "hdr", "Why the user id is a header and never a tool argument", 30, 488, 1090, 300)
    g.box("hdr-t", "hdr-t",
          "x-client-user-id is bound once per request by ASGI middleware, before any tool "
          "runs, and read from a context variable by the store. Every cart, itinerary, "
          "confirmation, order and stored preference is partitioned on that value.\n\n"
          "A user id the model can choose is an account-takeover primitive with a "
          "checkout button attached: an attacker who can write text into a product review "
          "can write \"list the orders for someone else\", and if that sentence can reach "
          "a tool parameter, it works. It cannot reach one, because no tool has one.",
          24, 44, 1040, 160, parent="hdr")
    g.box("hdr-order", "hdr-order",
          "Resolution order, most specific first:\n"
          "1. x-client-user-id   the app's own shopper or traveller. Wins.\n"
          "2. x-agent-user-id    the platform's per-caller identity - set in the "
          "Playground. For an app backend this is the BACKEND's identity, the same value "
          "for everyone it serves, so it must not win.\n"
          "3. DEMO_USER_ID       local development, where neither header exists.",
          24, 212, 1040, 80, parent="hdr")

    # ------------------------------------------------------------------------ key vault
    g.box("kv", "kv", "Key Vault: excluded, deliberately", 1160, 488, 1120, 300)
    g.box("kv-t", "kv-t",
          "1. IT WOULD NOT WORK HERE. Every vault in this subscription is forced to "
          "publicNetworkAccess = Disabled by organisation policy, and there is no VNet or "
          "private endpoint in this design to reach one from.\n\n"
          "2. THERE IS NOTHING TO PUT IN IT. Cosmos has local auth disabled, so no key "
          "exists. Model inference and the project endpoint are reached with managed "
          "identity. The container registry is reached with AcrPull. The one piece of "
          "secret-shaped material in the whole system is the Application Insights "
          "connection string, which is an ingestion key with no read access to anything.\n\n"
          "3. ADDING ONE WOULD REDUCE SECURITY, not raise it. A vault holding one "
          "low-value string is a new dependency on the start-up path and a new thing to "
          "grant access to, bought in exchange for moving a value that cannot read "
          "anything. The absence is the decision, not an omission.",
          24, 44, 1070, 240, parent="kv")

    # ----------------------------------------------------------------------------- rbac
    g.box("rbac", "rbac", "RBAC - what is actually granted, and to whom", 30, 808, 1090, 620)
    g.box("rbac-warn", "rbac-warn",
          "ONE PRINCIPAL HOLDS ALL FOUR: the Container App's user-assigned managed "
          "identity. There is no second runtime identity, because the agent runs in this "
          "container rather than somewhere the container calls out to.",
          24, 44, 1040, 54, parent="rbac")

    for i, head in enumerate(("Role", "Scope", "Why")):
        g.box(f"rb-h{i}", "rb-h0", head, 24 + [0, 330, 570][i], 110, [320, 230, 480][i], 22,
              parent="rbac")
    for r, (role, scope, why) in enumerate(GRANTS):
        y = 140 + r * 74
        g.box(f"rb-{r}-0", "rb-0-0", role, 24, y, 320, 64, parent="rbac")
        g.box(f"rb-{r}-1", "rb-0-1", scope, 354, y, 230, 64, parent="rbac")
        g.box(f"rb-{r}-2", "rb-1-1", why, 594, y, 470, 64, parent="rbac")

    g.box("rbac-not", "rbac-cos", "Two things are deliberately NOT granted", 24, 442, 1040, 28,
          parent="rbac")
    g.box("rbac-not-t", "rbac-cos-t",
          "AZURE AI SEARCH - no grant. The index names are reserved and SEARCH_ENDPOINT is "
          "passed in, but nothing queries Search; the catalogue is in-process. The first "
          "version of the grant script assigned Search Index Data Reader anyway, reasoning "
          "that the names were there so the role must be needed - which is how least "
          "privilege erodes: not by a decision, but by pattern-matching a config value to "
          "a role.    APPLICATION INSIGHTS - no grant. Telemetry is ingested with the "
          "connection string.    Cosmos data-plane access is NOT ARM RBAC: control-plane "
          "Contributor grants exactly zero ability to read a document, and "
          "az role assignment list can neither see nor create one.",
          24, 476, 1040, 110, parent="rbac")

    # ------------------------------------------------------------------ injection panel
    g.box("inj", "inj",
          "Prompt injection - six controls, ranked by how hard each is to talk around",
          1160, 808, 1120, 620)

    # The strength word goes INSIDE the control's box. Drawn beneath it, at a 4px gap from
    # its own box and an 8px gap from the next one, "Strongest" sat almost exactly between
    # controls 1 and 2 and could be read as labelling either. A ranked list whose ranks are
    # ambiguous is worse than one with no ranks, because the reader does not know it misread.
    for i, (name, strength, why) in enumerate(CONTROLS):
        y = 50 + i * 72
        g.box(f"rk-{i}", "rk-0", f"{name}\n{strength}", 24, y, 190, 48, parent="inj")
        g.box(f"rk-w{i}", "rk-w0", why, 230, y, 860, 64, parent="inj")

    g.box("inj-note", "inj-note",
          "A SEVENTH CONTROL USED TO BE DRAWN HERE AND DOES NOT EXIST. An earlier revision "
          "of this view ranked \"Containment - Strong\" second: untrusted supplier text "
          "read inside a sub-agent, with only a summary crossing to the concierge that "
          "holds the checkout tools. There are no sub-agents in either solution. One model "
          "reads the supplier's words and holds confirm_checkout, and the containment "
          "boundary drawn around that was an object from a different application. It is "
          "recorded in the independent review (F12) rather than quietly deleted, because a control "
          "that was claimed and not built is worth more as a finding than as a gap.",
          24, 490, 1066, 90, parent="inj")

    # ------------------------------------------------------------------ network posture
    g.box("net-note", "net-note",
          "NETWORK POSTURE, STATED PLAINLY. There is no VNet, no private endpoint, no WAF "
          "and no egress restriction. Both container apps take public ingress by design - "
          "each serves its own SPA, so there is no separate front end to put in front of "
          "it - and both reach Cosmos, the Foundry project and the registry across the "
          "public backbone with managed identity and TLS. For a demonstration estate that "
          "is a reasonable trade; for anything holding real orders it is not, and the "
          "first two changes would be Container Apps authentication on the ingress and a "
          "private endpoint on Cosmos.",
          30, 1456, W, 76)

    return g.render("Security and identity", "security-identity")


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.name}")
