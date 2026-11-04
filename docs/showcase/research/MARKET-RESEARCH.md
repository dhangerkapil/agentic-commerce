# Agentic commerce: market and positioning notes

Research behind the deck and the film in this folder. It was read on 3 and 4 November 2026 from public sources and is listed here so that anyone presenting can check each claim before using it. A figure appears in the deck only if its source was read. Anything that could only be confirmed second-hand is marked *(secondary)* and is not quoted on a slide. The deck's speaker notes cite these sources by number, slide by slide; [`../deck/src/facts.js`](../deck/src/facts.js) holds the full list.

## The numbers the deck uses

| Claim | Figure | Source | Date |
|---|---|---|---|
| US e-commerce spending through AI shopping agents by 2030 | $190 billion to $385 billion, 10% to 20% of the market | [Morgan Stanley Research](https://www.morganstanley.com/insights/articles/agentic-commerce-market-impact-outlook) | 8 Dec 2025 |
| Traffic to US retail sites from generative AI tools, 2025 holiday season, year on year | +693.4%. Adobe notes the base is still modest. | [Adobe Analytics](https://news.adobe.com/news/2026/01/adobe-holiday-shopping-season). Microsoft quotes the same figure in its [8 Jan 2026 retail announcement](https://news.microsoft.com/source/2026/01/08/microsoft-propels-retail-forward-with-agentic-ai-capabilities-that-power-intelligent-automation-for-every-retail-function/) | 7 Jan 2026 |
| Shoppers who would let an AI assistant buy without their approval | 7%. An online YouGov survey of 3,328 adults aged 18 to 65 in the UK (2,172) and the US (1,156), June 2026, about fashion and sportswear shopping. | [ACI Worldwide and YouGov](https://aciworldwide.gcs-web.com/news-releases/news-release-details/only-7-fashion-shoppers-trust-ai-buy-them-today-showing) | 16 Sep 2026 |

Other figures found but not used on slides:
- Adobe forecasts 2026 holiday traffic from AI to grow 130% ([Adobe](https://news.adobe.com/news/2026/09/adobe-us-holiday-shopping-season-to-hit-record), 28 Sep 2026).
- Visa reported a 4,700% rise in AI-driven traffic to US retail sites over a year ([Visa](https://investor.visa.com/news/news-details/2025/Visa-Introduces-Trusted-Agent-Protocol-An-Ecosystem-Led-Framework-for-AI-Commerce/default.aspx), 14 Oct 2025).
- BCG reports that 81% of US and 53% of European consumers expect to use AI shopping agents ([BCG](https://www.bcg.com/publications/2026/retailers-win-ai-shopping-agents), 2026).
- Mastercard projects that 1 in 10 consumers will routinely use agents to shop and pay by 2030 (Mastercard, 30 Sep 2026).
- Gartner forecasts more than $15 trillion of B2B purchases intermediated by AI agents by 2028 *(secondary: Digital Commerce 360, 28 Nov 2025)*.
- Only 23% of merchants could clearly identify both AI-driven traffic and AI-driven purchases. That is from 1,185 merchants in the US, Brazil and the UAE, fielded in March 2026, in a report commissioned by Visa Acceptance Solutions ([PYMNTS Intelligence, Global Digital Shopping Index: Merchant Edition](https://www.pymnts.com/wp-content/uploads/2026/06/PYMNTS-Intelligence-Global-Digital-Shopping-Index-Merchant-Edition-June-2026.pdf), June 2026). It is read from the report itself and quoted in the slide 3 speaker notes, not on a slide.

## Who moved, and when

| When | Who | What | Source |
|---|---|---|---|
| 29 to 30 Apr 2025 | Mastercard and Visa | Mastercard Agent Pay launches, naming Microsoft's Azure OpenAI Service and Copilot Studio. Visa Intelligent Commerce launches, naming Microsoft among its collaborators. | [Mastercard](https://investor.mastercard.com/investor-news/investor-news-details/2025/Mastercard-Unveils-Agent-Pay-Pioneering-Agentic-Payments-Technology-to-Power-Commerce-in-the-Age-of-AI/default.aspx), [Visa](https://usa.visa.com/about-visa/newsroom/press-releases.release.21361.html) |
| 16 Sep 2025 | Google | Agent Payments Protocol (AP2): signed intent and cart mandates. Donated to the FIDO Alliance on 28 Apr 2026. | [Google Cloud](https://cloud.google.com/blog/products/ai-machine-learning/announcing-agents-to-payments-ap2-protocol), [Google: AP2 donated to FIDO](https://blog.google/products-and-platforms/platforms/google-pay/agent-payments-protocol-fido-alliance/) |
| 29 Sep 2025 | OpenAI and Stripe | Agentic Commerce Protocol (ACP) and Instant Checkout in ChatGPT | [Stripe](https://stripe.com/newsroom/news/stripe-openai-instant-checkout) |
| 14 Oct 2025 | Visa | Trusted Agent Protocol, with Microsoft listed among the early partners | [Visa](https://investor.visa.com/news/news-details/2025/Visa-Introduces-Trusted-Agent-Protocol-An-Ecosystem-Led-Framework-for-AI-Commerce/default.aspx) |
| 8 Jan 2026 | Microsoft | Copilot Checkout and Brand Agents, announced at NRF | [Microsoft](https://news.microsoft.com/source/2026/01/08/microsoft-propels-retail-forward-with-agentic-ai-capabilities-that-power-intelligent-automation-for-every-retail-function/), [Microsoft Advertising](https://about.ads.microsoft.com/en/blog/post/january-2026/conversations-that-convert-copilot-checkout-and-brand-agents) |
| 11 Jan 2026 | Google, with retailers | Universal Commerce Protocol (UCP), covering the journey from discovery to order | [Google for Developers](https://developers.googleblog.com/en/under-the-hood-universal-commerce-protocol-ucp/) |
| 24 Mar 2026 | OpenAI | Extends ACP to product discovery in ChatGPT and lets merchants use their own checkout: OpenAI says the first version of Instant Checkout "did not offer the level of flexibility" it wanted. | [OpenAI](https://openai.com/index/powering-product-discovery-in-chatgpt/) |
| 18 Jun 2026 | Target | Shopping in Google AI Mode and Gemini, Microsoft Copilot and ChatGPT. Target says "the guest directs the experience and completely controls the purchasing decision". | [Target](https://corporate.target.com/press/fact-sheet/2026/06/conversational-ai) |

## The protocols, in one line each

- **MCP** (Model Context Protocol) connects an agent to tools and data. It is not specific to commerce.
- **A2A** (Agent2Agent) lets agents discover each other and delegate tasks. It was donated to the Linux Foundation in June 2025, with Microsoft a founding supporter.
- **ACP** (OpenAI and Stripe) hands a checkout from the agent to the merchant, paying with a shared payment token that has a spending limit.
- **AP2** (Google; donated to the FIDO Alliance in April 2026) carries consent proof: signed mandates bound to the exact items and price.
- **UCP** (Google, with retailers) carries messages for the whole journey and runs over A2A, MCP or REST.
- **Visa Trusted Agent Protocol** proves an agent's identity to merchants.
- **Visa Intelligent Commerce** and **Mastercard Agent Pay** provide tokenised payment credentials for agents.

**Branded agents already exist.** Microsoft Brand Agents (beta) puts a branded shopping assistant on Shopify and WooCommerce sites, and Salesforce Agentforce Commerce offers shopper, buyer and merchant agents. This reference is for teams that need their own orchestration, consent rules and evidence in their own Azure subscription. It complements Copilot Checkout and Brand Agents rather than replacing them.

**Honest scope.** This build does not implement ACP, AP2 or UCP. The agents are built with Microsoft Agent Framework, which supports MCP and A2A. Payments sit behind one adapter, so protocol and network adapters are pilot work. A Visa Intelligent Commerce adapter prototype is tested offline only, against simulated endpoints, and switched off: no request has reached Visa Intelligent Commerce. Separately, the merchant's Cybersource sandbox accepted a test authorization and its reversal built by this code; that is a processor check, not a Visa Intelligent Commerce result ([../../13-visa-prerequisites.md](../../13-visa-prerequisites.md)). Visa documents three stages before live use: sandbox, then certification (CTE), then production ([Visa](https://developer.visa.com/docs/visa-intelligent-commerce/production-readiness)).

## Buy, build or combine (slide 17): how the view was built

Slide 17 names real offerings with their published status, and says where each fits and how it relates to this reference. It does not score them. An earlier version graded categories of products against criteria chosen around this design; a review rightly called that a scorecard built for this solution to win, and it was retired. The view is built from these documents, and this is what established offerings document publicly:

| Category | Offerings read | What they document |
|---|---|---|
| Agent platforms | Google Cloud (AP2, Model Armor, multi-agent architecture), AWS Bedrock AgentCore | <ul><li>AP2 Cart Mandate binds the exact items and price, and the user signs it.</li><li>Model Armor screens agent and MCP traffic.</li><li>AgentCore returns numeric guardrail scores.</li><li>Both have audit trails, multi-agent patterns, and deploy into your own cloud account.</li></ul> |
| Commerce platforms | Salesforce Agentforce Commerce, Shopify (Agentic Storefronts, Catalog, UCP), commercetools AgenticLift | <ul><li>Idempotency keys.</li><li>Salesforce documents prompt-injection detection and audit trails.</li><li>Multi-agent Agentforce.</li><li>All three are hosted by the vendor.</li></ul> |
| Payment providers | Stripe (ACP, shared payment tokens), Adyen Agentic, PayPal Agentic Commerce Services | <ul><li>Required idempotency keys (Stripe ACP, Adyen).</li><li>PayPal's AP2 cart, signed by the merchant and approved by the user.</li><li>Tokens limited by amount, merchant and single use.</li><li>Payment-level fraud scoring.</li></ul> |

Several of these are strong where this reference is custom work: Stripe documents how to handle indeterminate payment outcomes without starting a new operation, Google's AP2 has the user sign the cart mandate, and Salesforce documents prompt-injection detection. "Not found in the documents read" is never treated as proof that a capability is absent.

Documentation read:
- Microsoft: [Copilot Checkout and Brand Agents](https://about.ads.microsoft.com/en/blog/post/january-2026/conversations-that-convert-copilot-checkout-and-brand-agents), [Brand agents overview](https://learn.microsoft.com/en-us/clarity/brand-agents/brand-agents-overview) (Microsoft Learn; beta, Shopify and WooCommerce; updated 17 Jul 2026)
- OpenAI: [Powering product discovery in ChatGPT (24 Mar 2026)](https://openai.com/index/powering-product-discovery-in-chatgpt/)
- Google Cloud: [AP2 announcement](https://cloud.google.com/blog/products/ai-machine-learning/announcing-agents-to-payments-ap2-protocol), [AP2 specification](https://github.com/google-agentic-commerce/AP2), [multi-agent architecture](https://cloud.google.com/architecture/multiagent-ai-system)
- AWS: [Bedrock AgentCore documentation](https://docs.aws.amazon.com/bedrock-agentcore/)
- Salesforce: [Agentforce Commerce](https://www.salesforce.com/news/stories/agentforce-commerce-announcement/), [prompt-injection detection](https://www.salesforce.com/blog/prompt-injection-detection/)
- Shopify: [agents](https://shopify.dev/docs/agents), [idempotent requests](https://shopify.dev/docs/api/usage/idempotent-requests)
- commercetools: [documentation](https://docs.commercetools.com/)
- Stripe: [documentation](https://docs.stripe.com/), [ACP specification](https://github.com/agentic-commerce-protocol), [Agentic Commerce Suite](https://stripe.com/blog/agentic-commerce-suite), [advanced error handling](https://docs.stripe.com/error-low-level)
- Adyen: [documentation](https://docs.adyen.com/)
- PayPal: [developer documentation](https://developer.paypal.com/)

## Gaps the industry itself names

- **No shared rule across card networks for liability or chargebacks when an agent makes a mistake.** One network announced a named purchase protection for agent transactions in April 2026, and said its specifications were still under development.
- **Merchants can't see agent-driven activity.** Only 23% of 1,185 merchants could clearly identify both AI-driven traffic and purchases ([PYMNTS Intelligence](https://www.pymnts.com/wp-content/uploads/2026/06/PYMNTS-Intelligence-Global-Digital-Shopping-Index-Merchant-Edition-June-2026.pdf), June 2026, commissioned by Visa Acceptance Solutions).
- **No single Know Your Agent standard.** Several efforts are running in parallel *(secondary)*.
- **Little regulatory clarity specific to shopping agents.** The EU's agreed PSD3 and PSR texts do not address autonomous agents initiating payments *(secondary: legal commentary)*.
- **Prompt injection against shopping and browsing agents is documented in public research.** Defences differ from vendor to vendor.
- **Each brand still owns the consent experience.** The protocols standardise the cryptography of consent and leave the screen the customer sees to each brand.

## Microsoft facts the deck relies on

Each status below was checked against Microsoft Learn or a Microsoft announcement on 3 or 4 November 2026:

| Fact | Status | Source |
|---|---|---|
| Foundry hosted agents | Generally available, announced 9 Jul 2026. Each hosted agent gets its own Microsoft Entra agent identity at deploy time; Foundry assigns it no RBAC roles. | [Microsoft Learn](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agents), [Azure Blog](https://azure.microsoft.com/en-us/blog/gpt-5-6-now-available-in-microsoft-foundry/), [agent identity](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/agent-identity) |
| Microsoft Entra Agent ID | Generally available since April 2026. An identity is created automatically, but access is granted explicitly with Azure RBAC. | [What's new in Agent ID](https://learn.microsoft.com/entra/agent-id/whats-new-agent-id) |
| Microsoft Agent Framework 1.0 | Generally available, April 2026. Supports MCP and A2A. | [Microsoft Agent Framework 1.0](https://devblogs.microsoft.com/agent-framework/microsoft-agent-framework-version-1-0/) |
| Memory in Foundry Agent Service | Public preview | [Microsoft Learn](https://learn.microsoft.com/azure/foundry/agents/concepts/what-is-memory) |
| Microsoft-Decision-1 | Available in Foundry with no preview label. No explicit general availability statement was found. Returns structured probabilities and scores, not explanations. Learn advises validating its scores on your own labelled examples and preferring them for relative ordering and thresholds rather than as absolute, calibrated ratings. Tier 1 quota starts at 2.16M tokens and 2,160 requests a minute. | [Microsoft Learn](https://learn.microsoft.com/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision), [quotas](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/quotas-limits), [Microsoft Command Line](https://commandline.microsoft.com/microsoft-decision-1-model-foundry/) |
| Azure Cosmos DB optimistic concurrency | A write with a stale ETag in `If-Match` is rejected with HTTP 412. | [Microsoft Learn](https://learn.microsoft.com/azure/cosmos-db/database-transactions-optimistic-concurrency) |
| Azure Key Vault keys | No export operation: an application hashes locally and asks the vault to sign, so the private key stays in the vault. | [Microsoft Learn](https://learn.microsoft.com/azure/key-vault/keys/about-keys-details) |
| Azure Container Apps | Scales to zero replicas when idle, with no usage charges at zero. | [Microsoft Learn](https://learn.microsoft.com/azure/container-apps/scale-app) |
| Agent tracing | OpenTelemetry traces in Application Insights; generally available for prompt and hosted agents. | [Microsoft Learn](https://learn.microsoft.com/en-us/azure/foundry/observability/concepts/trace-agent-concept) |
| Brand Agents | Beta. A branded assistant on Shopify and WooCommerce sites. | [Microsoft Learn](https://learn.microsoft.com/en-us/clarity/brand-agents/brand-agents-overview), updated 17 Jul 2026 |
| Copilot Checkout | Launched in the US on 8 Jan 2026. The merchant stays the merchant of record. | [Microsoft Advertising](https://about.ads.microsoft.com/en/blog/post/january-2026/conversations-that-convert-copilot-checkout-and-brand-agents) |
