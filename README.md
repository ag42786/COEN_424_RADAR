# COEN_424_RADAR
Coding in the cloud

## Layout: v1 and v2

Two Lambda functions serve the same `POST /triage` contract; an API Gateway
canary decides which one answers each request.

| Path | What it is |
| --- | --- |
| `v2/lambda_function.py` | v2 (AI agent) handler, deployed as `coen424-triage-v2-agent` |
| `v1/lambda_function.py` | v1 (deterministic) handler, deployed as `coen424-triage-v1-agent`. HTTP layer around `baseline.py` (fixed lookups and rules, no model) |
| `agent.py`, `tools/`, `report.py` | v2 agent core and the lookups. At the repo root so `python agent.py` and `test.py` keep working |
| `storage.py`, `secrets_loader.py` | Shared by both versions |
| `canary_poc/` | Throwaway API + stub Lambdas used to prove the traffic split |

```powershell
.\build_lambda.ps1 -Target v1 -Deploy    # build lambda-v1.zip and push it
.\build_lambda.ps1 -Target v2            # build lambda-v2.zip (no deploy)
python -m unittest discover -s tests -v  # includes v1/v2 contract checks
```

## Triage report webpage

The `web/` folder is a standalone frontend for **Coen424 Triage v2 Agent**.
It calls the existing Lambda API and renders the full Markdown report.

## Deterministic v1 triage

The deterministic v1 engine lives in `baseline.py` and shares the v2 input and
output contract. It is a separate Lambda (`v1/`) from the AI agent (`v2/`); the
API Gateway canary splits traffic between them, so no request or frontend
changes are needed and reports never name the version that produced them.

v1 runs a fixed sequence of existing domain investigation tools and applies
these rules in order:

- A reachable password form plus a matching brand favicon is **critical**.
- Password collection plus another brand link, or a copied favicon plus another
  brand link, is **high**.
- A lone password field or copied favicon, multiple vendor detections, a
  malicious browser-scan verdict, or a recently registered similar domain with
  a form is **medium**.
- An exact brand domain or redirect to the brand can be **benign** when the
  site is reachable and the available checks show no threat signal. Other
  cases are **low** and should be monitored.

Domain similarity and registration age are never sufficient by themselves;
certificate issuer is not a verdict signal. Missing or unavailable results
reduce confidence rather than being treated as safe. Rate-limited reputation
lookups and the quota-limited browser scan run only when earlier evidence meets
deterministic conditions. Confidence is high only for strong combined evidence
or a supported benign match, medium for complete but less conclusive evidence,
and low when important lookups are missing, unavailable, or unreachable.
Critical/high results recommend `takedown_request`, medium recommends
`escalate_to_analyst`, low recommends `monitor`, and benign recommends
`no_action`. v1 does not call an AI model and reports zero model tokens.

To run it locally with the same input interface, use
`python -c "import baseline; print(baseline.triage_domain('candidate.example', 'brand.example')['markdown'])"`.
v2 uses Claude to choose tools and assess findings dynamically; v1 uses the
fixed sequence and rules above. Both produce the same result and report shape.

```powershell
python -m http.server 8000 --directory web
```

Open http://localhost:8000. Upload the contents of `web/` to Cloudflare Pages
for a public URL. See [deployment instructions](Docs/report-webpage.md) for
the Lambda CORS update, hosting, verification, and SwaggerHub link.

Live report page: https://coen424-triage.pages.dev/

[openapi.yaml](openapi.yaml) is the complete SwaggerHub definition, including
the live API endpoint and links to the report page. Paste its contents into
the existing SwaggerHub API editor and save.
