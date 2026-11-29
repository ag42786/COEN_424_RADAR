# RADAR — AI-Assisted Development Prompts
**Risk Assessment for Domain Abuse & Reputation (RADAR)**  

These prompt are examples of prompts used in the development of RADAR, along with the human verification steps performed to validate each generated output.

---

### Prompt 1 — Deterministic v1 Baseline Microservice
**Tool Used:** GitHub Copilot (VS Code)

**Prompt Text:**
> Implement a simple deterministic v1 triage engine in baseline.py alongside our existing v2 agent. Inspect agent.py, the tool registry and report.py before making changes. Reuse the existing investigation functions directly, checking the SDK's .func access for decorated tools. Run registration, website, certificate and brand comparison checks in a fixed order; gate IP/domain reputation and browser analysis behind explicit suspicious-evidence rules and handle unreachable domains deterministically.
>
> Parse the existing JSON status envelopes and use straightforward, documented if/elif rules with explicit precedence for critical, high, medium, low and benign. Use the existing evidence fields, reduce confidence when checks are incomplete, and do not treat missing evidence or zero reputation detections as proof of safety. Match the v2 verdict fields (domain, risk_tier, confidence, recommended_action, summary, evidence) and internal result dictionary, including tool trail, raw results, Markdown, timestamp, duration and error. Reuse report.py and identify the correct report producer. Set version to v1 and both model token counts to zero; never invoke an LLM from v1.
>
> Add server-side selection through TRIAGE_VERSION in lambda_function.py, keeping v2 as the default and preserving the existing API and DynamoDB storage contract. Include baseline.py in the Lambda build script. Add mocked tests for benign, suspicious, unreachable and incomplete-evidence cases, repeatability and version selection. Keep changes small; do not add canary routing, endpoints or frontend changes. Run the backend tests and summarize the changes.

**Human Verification Step:** Reviewed the rule precedence, shared response structure, and zero-model-call behavior against the backend test suite (17 passing tests) and verified end-to-end execution on AWS.

---

### Prompt 2 — Standardized Investigation Tool Envelope
**Tool Used:** Claude Code

**Prompt Text:**
> Review the seven investigation functions across our existing tools/ package: check_registration, read_website, inspect_certificate, compare_to_brand, check_ip_reputation, check_domain_reputation and analyze_content. Standardize their return values as JSON strings using the shared ok() and problem() helpers in _common.py, with status set to ok, unavailable, rate_limited or error. Preserve the existing evidence fields and include a useful reason for unsuccessful lookups.
>
> Handle DNS, RDAP, HTTP and TLS failures, missing API credentials, malformed responses, HTTP 429 responses and urlscan polling timeouts without allowing network exceptions to escape into the agent loop. Preserve bounded network timeouts and distinguish normal negative findings from unavailable evidence. Do not expose secrets in error messages. Keep the typed @beta_tool signatures and docstrings compatible with Anthropic tool_runner, retain the existing ALL_TOOLS registry and preserve submit_verdict as the terminal structured verdict tool. Do not add new providers or tools. Verify that the outputs remain usable by agent.py and that failure cases produce valid JSON.

**Human Verification Step:** Inspected the shared helpers and tested representative success, timeout, missing-key, and rate-limit responses to confirm that evidence fields are preserved and valid status envelopes are returned without leaking secrets.

---

### Prompt 3 — Windows-to-Linux Lambda Packaging Script
**Tool Used:** Claude Code

**Prompt Text:**
> Create a PowerShell build script for deploying our Python application to AWS Lambda from Windows. The Lambda runtime is targeted at Python 3.13 on Linux x86_64, so install dependencies from requirements-lambda.txt into a clean build/ directory using pip with --platform manylinux2014_x86_64, the matching Python version and --only-binary=:all:. This is important for compiled packages such as cryptography, which must not be copied from Windows site-packages.
>
> Remove stale build output, copy only the required Lambda Python modules and tools/ package, and strip __pycache__ directories. Never copy .env or credentials; fail the build if .env is found in the staging directory. Secrets are loaded at runtime through secrets_loader.py and AWS SSM Parameter Store. Create lambda-deploy.zip with the handler and dependencies at the archive root, report its size and warn if it exceeds the direct-upload size limit. Keep the Python version configurable and stop on packaging errors. Include the deterministic baseline module when present in the deployment source. Do not deploy automatically or introduce new dependencies.

**Human Verification Step:** Ran the build script on Windows, inspected the generated ZIP archive for the handler, Linux-compatible wheels, and absence of `.env` files, and verified imports on the AWS Lambda Python 3.13 runtime.

---

### Prompt 4 — OpenAPI 3.0 Specification & Frontend Contract
**Tool Used:** Claude Code

**Prompt Text:**
> Generate or update our OpenAPI 3.0.3 specification for the existing synchronous POST /triage endpoint. Use lambda_function.py as the source of truth for the public HTTP contract and storage.py for the persisted record in DynamoDB table coen424-triage-runs. The request accepts nonempty domain and brand strings. Document the actual 200 response fields: run_id, domain, brand, version, risk_tier, confidence, recommended_action, summary, evidence, tools_called, duration_ms, input_tokens, output_tokens, error and report_markdown. Preserve nullable values where the handler permits incomplete assessments. Distinguish the public response from the internal verdict and database record rather than exposing every stored attribute.
>
> Document the existing 400, 500 and 504 responses, including a recoverable Markdown report on storage failure and the possibility that a gateway timeout occurs before Lambda finishes. Keep the API Gateway and Cloudflare Pages references consistent with the existing project. Align web/app.js with the same request and response fields, preserve loading and error handling, prevent duplicate submissions, and render Markdown through Marked and DOMPurify rather than inserting unsanitized HTML. Preserve the existing report import, download and print behavior and the Content Security Policy. Do not add routes, database fields or browser-side credentials. Validate the specification and use the existing backend and browser tests with mocked responses before suggesting a controlled live check.

**Human Verification Step:** Compared the OpenAPI schemas against the live Lambda response and DynamoDB record structure, and verified frontend report rendering, sanitization, and error handling across backend and browser tests.