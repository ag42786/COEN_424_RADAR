# COEN_424_RADAR
Coding in the cloud

## Layout: v1 and v2

Two Lambda functions serve the same `POST /triage` contract; an API Gateway
canary decides which one answers each request.

| Path | What it is |
| --- | --- |
| `v2/lambda_function.py` | v2 (AI agent) handler, deployed as `coen424-triage-v2-agent` |
| `v1/lambda_function.py` | v1 (deterministic) handler, deployed as `coen424-triage-v1-agent`. **Placeholder** returning a fixed response until the real v1 lands |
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
