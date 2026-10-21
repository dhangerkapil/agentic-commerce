"""Rebuild view 09, `09-deployment`, against the deployment path that exists.

Unlike view 08, this view was not mostly fiction. Its spine is right and was worth
keeping: there really are two images, two hosts, an agent manifest whose keys fail
silently, an ACR remote build, and no CI. `azure.yaml` really does declare a
`host: azure.ai.agent` service; `Dockerfile.agent`, `src/{package}/host.py` and the
`{solution}-host` console script all exist; `host.py` really does construct a
`ResponsesHostServer`. A previous note in this rebuild series recorded that "there is
no agent manifest, the agent is built in process" -- that note was wrong, and the
manifest panel below survives because of it. `build_agent` is called from BOTH
`api.py` and `host.py`; in-process construction is how the API degrades, not evidence
that the hosted agent is imaginary.

What was drifted, each item checked against a file before it was cut:

1. AN ENTIRE HOSTING TIER THAT IS NOT PROVISIONED. The old view gave each solution a
   static web host, a routing config file for it, a deploy step, and a rollback row.
   `infra/main.bicep` declares six resources and none of them is one; `azure.yaml`
   declares two services and neither is one. `Dockerfile`'s own header says the API
   image "also serves the built SPA from web/dist at /", and the Container App's
   ingress comment says "The SPA is served from this container, so the ingress is
   public by design." One tier, not two. This was the largest single defect: it
   invented a resource, a config file, an ordering constraint and a rollback story.

2. THE WRONG IDENTITY KIND. The old view said the API used a system-assigned managed
   identity. `infra/main.bicep:124` creates a user-assigned one and the Container App
   carries `type: 'UserAssigned'`. It also named a "Foundry Agent Consumer" role that
   `grant_roles.sh` never assigns -- the four real grants are AcrPull (in the
   template), Cognitive Services OpenAI User, Foundry User, and Cosmos DB Built-in
   Data Contributor scoped to one database.

3. TWO MANIFEST KEYS THAT ARE NOT IN THE MANIFEST. The old view warned that a content
   policy key "must be re-declared every deploy" and that a flag stops azd creating
   the shared project. Neither key appears in either `azure.yaml`. They are replaced
   here by two that do appear and do fail silently: the protocol version, pinned
   equal to `PROTOCOL_VERSION` in `host.py`, and the startup command, pinned equal to
   the image CMD. Both are documented as traps in `azure.yaml`'s own comments.

4. SKILLS AND A TOOLBOX. The deploy chain began at "skill bodies" and the order of
   operations had a skills-upload step and a toolbox-publish step, the latter marked
   THE GOOD FAILURE. There is no skills directory in either solution, and
   `TOOLBOX_NAME` appears exactly once per solution -- as a default in `config.py`,
   read by nothing. The retrieval-tool assertion that the good failure described does
   not exist either.

5. A SEARCH SERVICE AND THREE INDEXES, and an evaluation-objects row naming two
   rubric objects. Same finding as F12 and F19: `search_enabled` is declared and
   unread, no search client is constructed anywhere, retrieval is `inventory.py` over
   a JSON file, and evaluation is `evaluations/harness.py` run locally.

6. "5 consumed of the 23 present" model deployments. One is called.

7. A REGISTRY IN THE REUSED COLUMN. `infra/main.bicep` contains no `existing`
   reference at all; it creates the registry, the workspace, the environment, the
   identity, the role assignment and the app. `architectures/README.md` listed the
   registry as "shared and reused, never created" and is corrected alongside this.

## F20, found while sourcing this rebuild

`azure.yaml`'s agent `env:` block ships five variables into a running container that
nothing reads: the toolbox name, the search endpoint, the offers index, the judge
deployment and the embedding deployment. This is F19 -- config declared without a
consumer -- but one layer worse, because `config.py` at least keeps its dead settings
where a test could see them, whereas these are set at the deploy boundary, where a
wrong value produces no error, no log line and no behaviour change. It also carries
`OTEL_SERVICE_NAME` equal to the agent name, which F18 corrected to the `-api` form
in `config.py` and `infra/main.bicep`. Drawn in the last band rather than quietly
dropped, because the lines are really in the file and a reader will find them.

## Sourcing

Every figure and name here was read out of: `azure.yaml` (both solutions),
`infra/main.bicep`, `Dockerfile`, `Dockerfile.agent`, `src/{package}/host.py`,
`src/{package}/config.py`, `scripts/grant_roles.sh`, and `pyproject.toml`'s console
scripts. Nothing is carried over from the old view without a file behind it.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import Graph, styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "09-deployment.drawio"
STYLE_SRC = HERE / "_09-deployment.styles.drawio"
W = 2250

# ---------------------------------------------------------------------------------
# Band A. Shared estate against what each solution puts inside it.
# ---------------------------------------------------------------------------------
ESTATE = [
    ("Microsoft Foundry project\nreused by endpoint, never created",
     "travel-concierge-agent\none hosted agent, a new version per deploy",
     "shopping-concierge-agent\none hosted agent, a new version per deploy"),
    ("Azure OpenAI model deployments\n23 present in the project, one called",
     "nothing  --  0 created",
     "nothing  --  0 created"),
    ("Azure Cosmos DB account (shared)\nserverless, Entra-only",
     "database ac-travel",
     "database ac-shopping"),
    ("Application Insights (shared)\none component, three isolation axes",
     "nothing  --  0 created",
     "nothing  --  0 created"),
]

# The bottom row is the one the old view got backwards: everything here is created.
CREATED = (
    "Resource group {resource-group}\n\nSix resources per solution, all created by\n"
    "infra/main.bicep. No existing reference appears\nin that file anywhere.",
    "container registry  --  Log Analytics workspace\nContainer Apps environment  --  ac-travel-api\n"
    "user-assigned identity  --  one AcrPull assignment",
    "container registry  --  Log Analytics workspace\nContainer Apps environment  --  ac-shopping-api\n"
    "user-assigned identity  --  one AcrPull assignment",
)

# ---------------------------------------------------------------------------------
# Band B. Two images, two hosts. Both chains are five stages and neither has a CI step.
# ---------------------------------------------------------------------------------
AGENT_CHAIN = [
    ("Dockerfile.agent", "host.py, the agent, the instruction files.\nNo React build: the agent has no reason\nto carry one."),
    ("azd deploy", "From a laptop. The Foundry agent\nextension applies the manifest; the\nbicep template never sees the agent."),
    ("Remote build in the registry", "docker.remoteBuild: true. No local\ncontainer engine is needed, and the\ndaemon on this machine is not running."),
    ("A NEW VERSION", "create_version upserts BY NAME.\nThe previous version stays published\nand its image stays in the registry."),
    ("Hosted container in Foundry", "Serves the Responses protocol at\nversion 2.0.0, equal to PROTOCOL_VERSION\nin host.py. Refuses to start if misconfigured."),
]

API_CHAIN = [
    ("Dockerfile", "Two stages: npm ci and vite build\nfor web/dist, then an editable install\nso the SPA path still resolves."),
    ("azd deploy", "Matched to the Container App by the\nazd-service-name tag. Without the tag,\nprovision succeeds and deploy has no target."),
    ("Remote build in the registry", "Same registry, same reason. Pulled\nwith the user-assigned identity, which\nholds AcrPull on that registry only."),
    ("A NEW REVISION", "Single revision mode. Rollback is\nreactivating the previous revision;\nno traffic split is configured."),
    ("Container App, public ingress", "Port 8080. Serves the API and the SPA\nfrom one origin, which is why the SPA\nneeds no cross-origin configuration."),
]

# ---------------------------------------------------------------------------------
# Band C. Manifest keys. Six real ones -- two of the old six were not in the file.
# ---------------------------------------------------------------------------------
MANIFEST = [
    ("1. name  --  decides new agent vs new version",
     "The registered agent name, and it is NOT inherited from the service key above it. It must read "
     "travel-concierge-agent or shopping-concierge-agent in full. The data plane upserts by name, so a "
     "name one word short of the right one silently REPLACES a different live application and reports "
     "success. This is the only key here whose failure damages something outside the solution, and it is "
     "why a name check runs before a deploy starts.", True),
    ("2. env: in azure.yaml is what registers variables",
     "Not a sidecar agent file. A variable added anywhere else deploys, reports success, and is simply "
     "absent in the container. That is how an agent ends up emitting a laptop's build stamp from a "
     "deployed container: the value was set somewhere that looked plausible and was never read.", False),
    ("3. The telemetry connection string must NOT be set",
     "A hard 400 from the versions API -- it is reserved for platform use, as is every name beginning "
     "FOUNDRY_ or AGENT_. The runtime injects the project's own at start. It is also the reason the "
     "deployed agent holds no secret material of any kind: there is nothing in the manifest to leak.", True),
    ("4. language: docker, with a remote build",
     "A container deploy, not a code deploy. The image needs a pinned agent framework and a pinned "
     "OpenTelemetry; a code deploy resolves requirements at push time, so the versions that were "
     "evaluated and the versions that run are only equal by luck.", False),
    ("5. The protocol version is pinned in two places",
     "The manifest declares responses 2.0.0 and host.py declares PROTOCOL_VERSION. 1.0.0 and 2.0.0 are "
     "not compatible and the mismatch does not surface at deploy time: the version registers cleanly and "
     "then every invocation fails. A test asserts the two are equal, because nothing else would.", True),
    ("6. The startup command is a second copy of the image CMD",
     "The local run path uses the manifest value while the container uses its CMD. Drift between them "
     "shows up only in whichever of the two you did not test, which is normally the one you are not "
     "looking at when it breaks.", False),
]

# ---------------------------------------------------------------------------------
# Band D. Four grants. One in the template, three in a script, and two never made.
# ---------------------------------------------------------------------------------
GRANTS = [
    ("AcrPull", "infra/main.bicep", False,
     "Scoped to the registry the template created, not to the resource group. The only role assignment "
     "in the template, and the only one that can be, because it names a resource the template owns."),
    ("Cognitive Services OpenAI User", "grant_roles.sh", False,
     "On the model account. Data-plane access to the deployment the concierge calls."),
    ("Foundry User", "grant_roles.sh", True,
     "On the project. Broader than this solution needs -- tracked as F8, along with its reason string, "
     "which still describes publishing objects this solution does not create."),
    ("Cosmos DB Built-in Data Contributor", "grant_roles.sh", False,
     "NOT ARM RBAC. A separate assignment system, scoped to this solution's database rather than the "
     "account, so one solution's identity cannot read the other's containers."),
]

NOT_GRANTED = (
    "Two resources in the diagram above are deliberately NOT granted to the runtime identity: the "
    "telemetry component, because ingestion uses a connection string the platform injects rather than a "
    "role, and the search service, because no such client is ever constructed. Least privilege here is "
    "not a claim -- it is the absence of two lines in a script that was easy to write."
)

# ---------------------------------------------------------------------------------
# Band E. Order of operations. Six steps; the old view had eleven, five of which
# provisioned things that do not exist.
# ---------------------------------------------------------------------------------
ORDER = [
    ("0. RBAC  --  ARM roles, then the Cosmos data role", "before everything", False,
     "ARM propagation lags about a minute; data-plane roles on the model account lag longer. Grant first, "
     "then go and make coffee. A deploy run inside that window fails in a way that looks like a bad name."),
    ("1. Cosmos database, containers, TTL", "before step 3", False,
     "The first tool call fails at runtime, inside a user's turn. Nothing earlier in the deploy notices."),
    ("2. azd provision", "before step 3", False,
     "Creates the registry, workspace, environment, identity and app. Outputs the principal id that step 0 "
     "needed -- which is why step 0 is run again, not instead."),
    ("3. azd deploy  --  the agent", "before step 4", True,
     "Registers a new version. If the manifest name is wrong this is the step that overwrites someone "
     "else's agent, and the step reports success either way."),
    ("4. azd deploy  --  the API and the SPA", "before step 5", False,
     "One image, one revision, one public origin. If step 3 has not run the UI loads and every turn fails."),
    ("5. Smoke test, then the isolation test", "before trusting any of it", False,
     "The isolation test is the one that matters: prove travel traffic never appears under the shopping "
     "filters, and the reverse. A shared telemetry component makes that a property to be tested, not assumed."),
]

TRAPS = [
    ("The Cosmos role assignment duplicates instead of failing",
     "Creating one without an explicit assignment id mints a fresh identifier on every call, so a re-run "
     "does not error -- it ADDS another identical assignment. The tenth run leaves ten. Nothing surfaces "
     "this except reading the list."),
    ("Role names in this tenant differ from the documentation",
     "The documented name for project access does not resolve here; the role that does is named "
     "differently. A grant script must try the real name and must REPORT an unknown role rather than "
     "counting it as done, or a deploy proceeds with an identity that cannot reach the project."),
]

# ---------------------------------------------------------------------------------
# Band F. Rollback. Three rows; the old view had six, three of them for objects that
# do not exist.
# ---------------------------------------------------------------------------------
ROLLBACK = [
    ("Agent", False, "Repoint to the previous version. The image is still in the registry and the "
     "previous version was never mutated."),
    ("API and SPA", False, "Reactivate the previous Container Apps revision. One revision is active at a "
     "time; there is no traffic split to unwind."),
    ("Cosmos", True, "NO ROLLBACK. Schema changes must be additive. This is the only row here where "
     "getting it wrong costs more than a redeploy."),
]

# ---------------------------------------------------------------------------------
# Band G. The two honesty panels.
# ---------------------------------------------------------------------------------
BY_HAND = (
    "Six objects per solution are made before a deploy and outside it. There is no\n"
    "hook in the manifest, so nothing re-creates them and nothing checks them:\n\n"
    "  four skills      one command each, from skills/.../SKILL.md\n"
    "  one toolbox      created from toolbox.yaml, then deployed, then published\n"
    "  one memory store provision_memory.py, with its chat and embedding models\n\n"
    "The Cosmos database and its six containers are the same shape of gap:\n"
    "provision_cosmos.sh is a script a reader runs, not a step a deploy takes.\n\n"
    "Deploying without them leaves an agent that starts, records a guardrail event\n"
    "and serves the in-image tools alone. That degradation is designed, and it is\n"
    "also indistinguishable from a healthy deploy unless the event is read.\n\n"
    "F20 is closed and this panel replaces it. Four of the five variables it named\n"
    "were deleted. The fifth came back with something behind it, beside three more,\n"
    "and a test now walks manifest key to config field to consumer for all four."
)

REMOVED = (
    "Drawn in the previous revision of this view, and removed because no file\n"
    "supports it. Named in English on purpose: a reader who copies an identifier\n"
    "out of an architecture diagram will spend an afternoon looking for it.\n\n"
    "  --  a static web hosting tier per solution, its routing config file, its\n"
    "      deploy step and its rollback row. The API image serves the SPA.\n"
    "  --  a system-assigned identity, and a project role that is never assigned.\n"
    "  --  two manifest keys that are not in either manifest: a content policy\n"
    "      block, and a flag said to stop azd altering the shared project.\n"
    "  --  an automated skills-upload and toolbox-publish step. The objects\n"
    "      themselves are real and are declared in the repo; the step that\n"
    "      would create them is the gap in the panel to the left.\n"
    "  --  a search service, three indexes, and two named evaluation objects.\n"
    "  --  a claim that five model deployments are consumed. One is called."
)


def build() -> str:
    g = Graph(styles_of(STYLE_SRC))

    def left(sid: str, size: int | None = None, pad: int = 12, top: int = 6) -> str:
        """A pinned style, re-aligned. draw.io takes the last value for a repeated key,
        so appending is an override -- which keeps the colour decisions in the pin."""
        st = f"{g.s(sid)}align=left;verticalAlign=top;spacingLeft={pad};spacingRight={pad};spacingTop={top};"
        return st + (f"fontSize={size};" if size else "")

    def mid(sid: str, size: int | None = None, pad: int = 12) -> str:
        st = f"{g.s(sid)}align=center;verticalAlign=middle;spacingLeft={pad};spacingRight={pad};"
        return st + (f"fontSize={size};" if size else "")

    g.box("title", "title", "Deployment: two images, two hosts, and no pipeline", 20, 18, 2210, 40)
    g.box("subtitle", "subtitle",
          "Everything below runs from a laptop with az, azd and an Entra identity holding the operator roles from view 06. "
          "There is no build agent and no service connection: the deploy path is readable end to end and every step is a "
          "command a reader can run. NOT EXECUTED -- no provision, no deploy and no image build has been run against these "
          "files, which azure.yaml states in the same words. This view describes a path that is written and tested, not one "
          "that has been travelled.",
          20, 62, 2210, 74)

    # -- Band A ---------------------------------------------------------------------
    g.box("sc", "sc", "Shared estate, and what each solution puts inside it", 20, 152, 2210, 546)
    for i, (sid, label) in enumerate((
            ("sc-h0", "Reused  --  never created, never modified"),
            ("sc-h1", "Travel creates inside it"),
            ("sc-h2", "Shopping creates inside it"))):
        g.box(f"h-{i}", sid, label, (20, 730, 1475)[i], 56, (690, 725, 715)[i], 46, parent="sc")
    tints = ("sc-0-0", "sc-0-1", "sc-0-2")
    for r, row in enumerate(ESTATE):
        for c, text in enumerate(row):
            g.box(f"e-{r}-{c}", tints[c], text,
                  (20, 730, 1475)[c], 118 + r * 74, (690, 725, 715)[c], 64, parent="sc",
                  style=mid(tints[c], pad=10))
    for c, text in enumerate(CREATED):
        g.box(f"cr-{c}", tints[c], text,
              (20, 730, 1475)[c], 418, (690, 725, 715)[c], 108, parent="sc",
              style=left(tints[c], pad=12, top=10))

    g.box("sc-note", "sc-note",
          "Every row above the last one is pre-existing and load-bearing for other workloads: nothing in this deployment "
          "creates, resizes, reconfigures or deletes one. The last row is the opposite -- it is created in full, per solution, "
          "and an earlier revision of this view and of the architecture README both listed the registry in the wrong column.",
          20, 710, 2210, 48, style=left("sc-note", pad=0, top=0))

    # -- Band B ---------------------------------------------------------------------
    g.box("b-head", "title", "Two images, two hosts", 20, 774, 1100, 32,
          style=g.s("title") + "fontSize=19;")
    g.box("b-sub", "sc-note",
          "They are separate images, not one image with a switch, because the two fail differently on purpose: the API "
          "degrades to the offline planner when the model is unreachable, and the agent host refuses to start. An image "
          "that could be either would have to choose one of those behaviours at runtime.",
          20, 812, 2210, 48, style=left("sc-note", pad=0, top=0))

    for row, (chain, pre, tint) in enumerate(((AGENT_CHAIN, "ag", "adc-4"), (API_CHAIN, "ap", "adc-0"))):
        y = 876 + row * 152
        for i, (head, body) in enumerate(chain):
            emph = i == 3
            g.box(f"{pre}-{i}", "adc-0", f"{head}\n\n{body}", 20 + i * 442, y, 414, 132,
                  style=left("adc-4" if emph else tint, size=12, pad=12, top=10))
        for i in range(len(chain) - 1):
            g.edge(f"{pre}e-{i}", "adc-0", "", f"{pre}-{i}", f"{pre}-{i+1}")

    # -- Band C ---------------------------------------------------------------------
    g.box("c-head", "title", "Six keys in azure.yaml that are silent when wrong", 20, 1196, 1400, 32,
          style=g.s("title") + "fontSize=19;")
    g.box("c-sub", "sc-note",
          "Silent means the deploy reports success. Every one of these produces a working deployment of the wrong thing, "
          "and four of the six produce no log line anywhere saying so.",
          20, 1234, 2210, 30, style=left("sc-note", pad=0, top=0))
    for i, (head, body, warn) in enumerate(MANIFEST):
        # Three across, two down. `divmod(i, 3)` yields (row, col) in that order; taking
        # it as (col, row) lays six cards out as 2x3 and drops the last pair on top of
        # the next band's heading, which is what the first render did.
        row, col = divmod(i, 3)
        x = 20 + col * 740
        y = 1282 + row * 214
        g.box(f"mf-{i}h", "mft-0h" if warn else "mft-1h", head, x, y, 712, 54,
              style=mid("mft-0h" if warn else "mft-1h", pad=10))
        g.box(f"mf-{i}b", "mft-0b", body, x, y + 60, 712, 144,
              style=left("mft-0b", size=12, pad=2, top=2))

    # -- Band D ---------------------------------------------------------------------
    g.box("d-head", "title", "Identity: one grant in the template, three in a script", 20, 1730, 1500, 32,
          style=g.s("title") + "fontSize=19;")
    g.box("d-sub", "sc-note",
          "The split is deliberate. Data-plane roles on shared resources are not granted from a template anyone can run -- "
          "that would be a privilege escalation with a deployment's name on it. The template outputs the principal id and a "
          "script assigns the rest, one scope at a time, so what was granted is visible in a shell history.",
          20, 1768, 2210, 48, style=left("sc-note", pad=0, top=0))
    for r, (role, where, warn, why) in enumerate(GRANTS):
        y = 1830 + r * 66
        g.box(f"g-{r}k", "mft-0h" if warn else "ws-0k", role, 20, y, 470, 56,
              style=mid("mft-0h" if warn else "ws-0k", size=13, pad=10))
        g.box(f"g-{r}s", "ws-0k", where, 502, y, 250, 56, style=mid("ws-0k", size=12, pad=6))
        g.box(f"g-{r}v", "ws-0v", why, 766, y, 1464, 56, style=left("ws-0v", size=12, pad=4, top=6))
    g.box("d-note", "sc-note", NOT_GRANTED, 20, 2100, 2210, 48, style=left("sc-note", pad=0, top=0))

    # -- Band E ---------------------------------------------------------------------
    g.box("e-head", "title", "Order of operations", 20, 2176, 1100, 32,
          style=g.s("title") + "fontSize=19;")
    for r, (step, before, warn, why) in enumerate(ORDER):
        y = 2226 + r * 66
        g.box(f"o-{r}", "ord-4" if warn else "ord-0", step, 20, y, 600, 56,
              style=left("ord-4" if warn else "ord-0", size=13, pad=12, top=16))
        g.box(f"o-{r}p", "ws-0k", before, 632, y, 200, 56, style=mid("ws-0k", size=12, pad=6))
        g.box(f"o-{r}c", "ws-0v", why, 846, y, 1384, 56, style=left("ws-0v", size=12, pad=4, top=6))

    g.box("t-head", "title", "Two idempotency traps in step 0", 20, 2636, 1100, 30,
          style=g.s("title") + "fontSize=17;")
    for i, (head, body) in enumerate(TRAPS):
        x = 20 + i * 1120
        g.box(f"tr-{i}h", "idem-1", head, x, 2680, 1090, 48, style=mid("idem-1", pad=10))
        g.box(f"tr-{i}b", "ws-0v", body, x, 2736, 1090, 82, style=left("ws-0v", size=12, pad=4, top=4))

    # -- Band F ---------------------------------------------------------------------
    g.box("f-head", "title", "Rollback is version selection", 20, 2846, 1200, 32,
          style=g.s("title") + "fontSize=19;")
    g.box("f-sub", "sc-note",
          "There is no blue/green and no traffic split anywhere in this deployment. Three things can be rolled back and one "
          "of them cannot.",
          20, 2884, 2210, 30, style=left("sc-note", pad=0, top=0))
    for r, (what, warn, how) in enumerate(ROLLBACK):
        y = 2926 + r * 62
        g.box(f"rb-{r}k", "rb-1k" if warn else "ws-0k", what, 20, y, 400, 52,
              style=mid("rb-1k" if warn else "ws-0k", size=13, pad=8))
        g.box(f"rb-{r}v", "ws-0v", how, 434, y, 1796, 52, style=left("ws-0v", size=12, pad=4, top=4))

    # -- Band G ---------------------------------------------------------------------
    for i, (head, body, sid) in enumerate((
            ("Made by hand, before a deploy and outside it", BY_HAND, "idem-1"),
            ("Drawn before, and removed", REMOVED, "mft-1h"))):
        x = 20 + i * 1120
        g.box(f"z-{i}h", sid, head, x, 3128, 1090, 48, style=mid(sid, pad=10))
        g.box(f"z-{i}b", "ws-0v", body, x, 3184, 1090, 268,
              style=left("ws-0v", size=12, pad=6, top=6))

    g.box("foot", "sc-note",
          "Sources: azure.yaml and infra/main.bicep in both solutions, Dockerfile, Dockerfile.agent, "
          "src/{package}/host.py, src/{package}/config.py, scripts/grant_roles.sh, and the console scripts in "
          "pyproject.toml, plus the skill and toolbox declarations each solution ships. The left panel is the gap that is "
          "still open; the right one is what this view used to claim and no longer does. Both are here because a "
          "deployment diagram that only shows the automated path is a diagram of a system nobody has deployed.",
          20, 3470, 2210, 48, style=left("sc-note", pad=0, top=0))

    return g.render("09-deployment", "ac-deployment-v2")


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.name}")
