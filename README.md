# COEN_424_RADAR
Coding in the cloud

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
