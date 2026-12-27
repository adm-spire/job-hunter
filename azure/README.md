# Azure deployment (local browser runner)

This deploys the **control plane** to Azure Container Apps while the browser stays on your own PC.

## Resources created by `main.bicep`

- Azure Container Registry (API + web images)
- Log Analytics + Container Apps environment
- Container Apps: `jobhunter-api` (FastAPI, external :8000) and `jobhunter-web` (Next.js, external :3000)
- PostgreSQL Flexible Server + `jobhunter` database
- Storage Account + `jobhunter-resumes` blob container
- Key Vault (DeepSeek key, UI token) with a user-assigned managed identity + Key Vault Secrets User role

## First deployment

```bash
az group create -n jobhunter-rg -l eastus
az deployment group create -g jobhunter-rg -f azure/main.bicep \
  -p namePrefix=jobhunter \
     apiImage=<acr>.azurecr.io/jobhunter-api:latest \
     webImage=<acr>.azurecr.io/jobhunter-web:latest \
     deepseekApiKey="$DEEPSEEK_API_KEY" \
     postgresAdminPassword="$POSTGRES_ADMIN_PASSWORD" \
     uiToken="$JOBHUNTER_UI_TOKEN" \
     allowedUser="you@example.com"
```

Prefer a two-step flow: first deploy infra with placeholder images (or build/push images manually from Dockerfiles), then update container apps with the real images.

## GitHub Actions

`.github/workflows/deploy.yml` builds/pushes both Docker images to ACR and updates the Container Apps on push to `main`. Required repository secrets/variables:

- `AZURE_CREDENTIALS` — service principal JSON (`az ad sp create-for-rbac --sdk-auth ...` with Contributor on the resource group + AcrPush)
- `AZURE_RESOURCE_GROUP` — e.g. `jobhunter-rg`
- `ACR_NAME` — registry name
- `API_APP_NAME` / `WEB_APP_NAME` — `jobhunter-api` / `jobhunter-web`
- `DEEPSEEK_API_KEY`, `POSTGRES_ADMIN_PASSWORD`, `JOBHUNTER_UI_TOKEN` (for the initial Bicep deployment only)

## Security notes

- The web app embeds `JOBHUNTER_UI_TOKEN` in its runtime page config so browser REST/WebSocket calls can authenticate. Treat the web URL as private for personal use, or front both apps with Entra ID / Front Door / App Service authentication and set `JOBHUNTER_AUTH_MODE=entra` plus `JOBHUNTER_ALLOWED_USER`.
- Make sure the API and web apps are reachable over HTTPS only; PostgreSQL is configured for "Allow Azure Services" firewall access, narrow it further for production.
- Resume blobs are stored in Azure Blob Storage; profile/answers/runs/usage live in PostgreSQL. Enable backups and key rotation as needed.

## Connect the local runner

1. Open the web UI (Azure web app URL) → click **Copy full connect command** (or copy the token from **Runner status**).
2. On your PC (with Chrome/Edge + Playwright Extension installed and the job application tab open):

```bash
uv sync
uv run jobhunter connect --server https://<api-fqdn> --token <runner-token>
```

3. The UI shows the runner **connected**. Click **Start run**; approve/reject/edit tool calls in the web UI, answer `ask_user` questions, and watch token usage update live.
