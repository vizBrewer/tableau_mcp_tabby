# Tableau MCP Tabby 🐱

A streaming AI chat interface for Tableau data analysis, featuring real-time agent thinking steps and enhanced user experience. Built on the Tableau MCP (Model Context Protocol) with LangChain integration.

> **Credits:** This project is derived from [Will Sutton](https://github.com/wjsutton)'s excellent [tableau_mcp_starter_kit](https://github.com/TheInformationLab/tableau_mcp_starter_kit) created at [The Information Lab](https://github.com/TheInformationLab). The original work provided the foundation for Tableau MCP integration with LangChain.
![tabby zoomed copy (1)](https://github.com/user-attachments/assets/c936f3d3-88cc-4238-9e9e-3d6584da08ee)

## ✨ Key Features

- **🔄 Real-time Streaming**: Watch the AI agent think through your questions step-by-step
- **🤖 Multiple LLM Providers**: Support for OpenAI, AWS Bedrock, and easily extensible for other providers
- **🐱 Personalized Interface**: Custom cat favicon and friendly UI included, easily updated
- **📊 Natural Language Queries**: Ask questions about your Tableau data in plain English
- **🎯 Smart Error Handling**: Improved schema validation and error recovery
- **📱 Responsive Design**: Works on desktop and mobile devices
- **🔧 Dashboard Extension**: Embed directly into Tableau dashboards *Under Continued Construction*
- **📝 Flexible Callbacks**: Choose between FileCallbackHandler, Langfuse, or no callbacks


**Architecture Note:** This application talks to a Tableau MCP server over a streamable-HTTP interface, and runs in one of two modes (chosen automatically — see [MCP mode](#-mcp-mode-local-vs-hosted-oauth)):

- **Local mode (default):** connects to a **self-hosted** Tableau MCP server with no end-user auth. Embedding, catalog sync, and VDS stat cards use a Connected App (Direct Trust) JWT.
- **Hosted mode:** connects to **Tableau's hosted MCP at `mcp.tableau.com`** using **per-user OAuth 2.1** — each visitor signs in with their own Tableau account and the chat agent queries as that user, enforcing their real permissions. Enabled by setting `APP_BASE_URL`.
## 📋 Prerequisites

- **Tableau Server 2025.1+** or **Tableau Cloud** ([Free trial available](https://www.tableau.com/en-gb/developer))
- **Python 3.11+** - [Download Python](https://python.org/downloads/)
- **Node.js 22.15.0 LTS** - [Download Node.js](https://nodejs.org/)
- **Git** - [Download Git](https://git-scm.com/downloads/)
- **LLM Provider Credentials**:
  - **OpenAI**: API key from [OpenAI Platform](https://platform.openai.com/)
  - **AWS Bedrock**: AWS Access Key ID, Secret Access Key, and Region (requires Bedrock access enabled)

## ⚠️ Data Privacy Notice

This application sends Tableau data to external AI models. For production use with sensitive data:
- Use the sample dataset for testing
- Consider configuring AWS Bedrock for private model hosting, or other on-premise AI solutions
- Review your organization's data governance policies
- All queries and results are sent to the configured LLM provider

## 🛠️ Installation

### 1. Install Tableau MCP Server this will be on a separate machine. 
#### There is an environment template included in this repo for reference purposes

#### Be sure the node.js version is at least 22.15

```bash
node -v
git clone https://github.com/tableau/tableau-mcp.git
cd tableau-mcp
#build .env file
npm install
npm run build
```


### 2. Clone This Repository

```bash
git clone https://github.com/yourusername/tableau_mcp_tabby.git
cd tableau_mcp_tabby
```

### 3. Set Up Python Environment

```bash
# Create virtual environment
python -m venv .venv

# Activate it
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

## ⚙️ Configuration

### 1. Environment Setup

Copy the template and configure your settings:

```bash
cp .env_template .env
```

Edit `.env` with your credentials:

```env
# Tableau MCP Configuration
# The app runs in one of two modes, chosen automatically by whether APP_BASE_URL
# is set:
#
#  LOCAL MODE (default, nothing below under "Hosted mode" needed):
#    Connects to a self-hosted MCP with NO auth and NO sign-in (original behavior).
TABLEAU_MCP_HTTP_URL=http://localhost:3927/tableau-mcp
#
#  HOSTED MODE (set APP_BASE_URL to enable):
#    Connects to Tableau's hosted MCP (mcp.tableau.com) with per-user OAuth 2.1 —
#    each visitor signs in once and the agent queries as that user. APP_BASE_URL
#    must be the app's PUBLIC HTTPS base URL, because Tableau's servers fetch the
#    OAuth client-metadata document from it (the browser handles the redirect, so
#    that part works on localhost — it's the metadata fetch that needs to be
#    reachable). For local testing, a one-command tunnel works:
#      cloudflared tunnel --url http://localhost:8000
# APP_BASE_URL=https://your-public-host
# TABLEAU_MCP_URL=https://mcp.tableau.com   # default; override only if needed
# OAUTH_CLIENT_ID=https://your-public-host/oauth/client-metadata.json  # default derived from APP_BASE_URL
# OAUTH_SCOPES=...   # default: ALL scopes the server advertises (the hosted MCP rejects tokens missing any of its required scopes). Set this to override.
# SESSION_COOKIE_SECRET=change-me-to-a-long-random-string   # signs the session cookie (required in prod)

# Model Provider Configuration
MODEL_PROVIDER=openai          # Options: "openai" or "aws"
MODEL_USED=gpt-5               # Model name (e.g., "gpt-5", "gpt-4-turbo" for OpenAI)
MODEL_TEMPERATURE=0            # Temperature setting (0-2)

# OpenAI Configuration (required if MODEL_PROVIDER=openai)
OPENAI_API_KEY=your-openai-api-key

# AWS Bedrock Configuration (required if MODEL_PROVIDER=aws)
AWS_ACCESS_KEY_ID=your-aws-access-key-id
AWS_SECRET_ACCESS_KEY=your-aws-secret-access-key
AWS_REGION=us-east-1           # AWS region where Bedrock is available
# AWS_SESSION_TOKEN=optional   # Only needed for temporary credentials

# Optional: Langfuse Observability
# Set to "true" to enable Langfuse tracing false for local file tracing or none for no tracing
USE_LANGFUSE=none             
LANGFUSE_PUBLIC_KEY=your-public-key
LANGFUSE_SECRET_KEY=your-secret-key
LANGFUSE_HOST=https://us.cloud.langfuse.com
```

### 2. Model Provider Selection

Choose your LLM provider by setting `MODEL_PROVIDER`:

- **OpenAI** (`MODEL_PROVIDER=openai`): Requires `OPENAI_API_KEY`
  - Popular models: `gpt-5`, `gpt-4-turbo`, `gpt-3.5-turbo`
  
- **AWS Bedrock** (`MODEL_PROVIDER=aws`): Requires AWS credentials
  - Popular models: `anthropic.claude-3-sonnet-20240229-v1:0`, `anthropic.claude-3-5-sonnet-20241022-v2:0`
  - Ensure Bedrock is enabled in your AWS account and region

### 3. Callback Handler Configuration

Control tracing and logging behavior:

- **FileCallbackHandler** (default when `USE_LANGFUSE=false`): Writes traces to `.logs/agent_trace.jsonl`
- **Langfuse** (`USE_LANGFUSE=true`): Sends traces to Langfuse cloud for observability
- **None**: Disable callbacks by setting environment to neither option

## 🔐 MCP mode: local vs hosted OAuth

The app picks its mode from whether **`APP_BASE_URL`** is set.

### Local mode (default)
Leave `APP_BASE_URL` unset. The chat agent connects to your **self-hosted** MCP at
`TABLEAU_MCP_HTTP_URL` (default `http://localhost:3927/tableau-mcp`) with no sign-in — the
original behavior. This is the simplest path for local development. Continue to the
"Start Tableau MCP Server" section below.

### Hosted mode (per-user OAuth against `mcp.tableau.com`)
Set `APP_BASE_URL` and the agent connects to Tableau's hosted MCP. Each visitor signs in
with their own Tableau account (OAuth 2.1 + PKCE); the agent then queries Tableau **as that
user**, so their own permissions apply. No self-hosted MCP server is needed in this mode.

**Why `APP_BASE_URL` must be a public HTTPS URL:** Tableau has no dynamic client
registration, so the OAuth `client_id` is a **Client ID Metadata Document** served by this
app at `${APP_BASE_URL}/oauth/client-metadata.json`. Tableau's servers fetch that URL during
sign-in, so it must be internet-reachable. (The login redirect itself goes through the
browser, so only that metadata fetch needs to be public.)

**Local testing:** expose the app with a tunnel and point `APP_BASE_URL` at it:

```bash
cloudflared tunnel --url http://localhost:8000     # prints an https URL
# set APP_BASE_URL to that URL in .env, restart, and open the app via the tunnel URL
```

A random quick-tunnel URL changes each run; for a stable URL use a named cloudflared tunnel,
an ngrok reserved domain, Tailscale Funnel, or deploy to a host with a fixed domain.

**Scopes:** the hosted MCP requires its full advertised scope set (it rejects tokens missing
any), so by default the app requests **all** scopes Tableau advertises. Read-only is therefore
enforced by the agent's prompt/tools and your Tableau role — not by withholding scopes.
Override with `OAUTH_SCOPES` if needed.

**Sessions persist across restarts:** OAuth tokens are stored server-side (keyed by a signed
`HttpOnly` cookie) and persisted to `config/oauth_tokens.json` (gitignored, `0600`), so a
restart doesn't force everyone to sign in again. Set a stable `SESSION_COOKIE_SECRET` so the
cookie stays valid across restarts. **Run a single worker** (state is per-process). On an
ephemeral filesystem (e.g. Heroku dynos) that file is wiped on restart — use a shared/DB-backed
store there instead.

### 2. Start Tableau MCP Server (local mode only)

**Important:** The MCP server must be running before starting the web application.

In the tableau-mcp directory:

```bash
# HTTP mode (required for this application)
npm run serve:http
```

The MCP server will start on port 3927 by default. Ensure it's accessible at the URL configured in your `.env` file (default: `http://localhost:3927/tableau-mcp`).

## 🏃‍♂️ Running the Application

### Development Mode

**Prerequisites:** Ensure the Tableau MCP server is running

```bash
# Activate virtual environment (if not already active)
source .venv/bin/activate  # macOS/Linux
# or
.venv\Scripts\activate     # Windows

# Start the application
python web_app.py
```

Open your browser to `http://localhost:8000` and start chatting with your data!

### Production Deployment

⚠️ **Important:** This application uses in-memory session storage and is **NOT compatible with multi-worker deployments**. It has been verified to work with **single worker, multi-threaded** configurations on **Amazon Linux 2023**.

#### Architecture Options

**Option 1: Single EC2 Instance (Recommended for simpler deployments)**
- Both the web application and MCP server run on the same EC2 instance
- Simpler setup and deployment
- Lower network latency (localhost communication)
- Single machine to manage
- Requires both Node.js and Python installed

**Option 2: Separate Instances**
- Web application and MCP server on different EC2 instances
- Better isolation and security boundaries
- Can scale components independently
- Requires network configuration between instances

#### Deployment on Amazon Linux 2023 (EC2)

1. **Install prerequisites:**

```bash
# Install Node.js (required for MCP server if running on same instance)
curl -fsSL https://rpm.nodesource.com/setup_22.x | sudo bash -
sudo yum install -y nodejs

# Install Python 3.11+ (usually pre-installed on Amazon Linux 2023)
python3 --version
# If needed: sudo yum install -y python3.11 python3.11-pip python3.11-venv
```

2. **Set up Tableau MCP Server (if running on same instance):**

```bash
# Clone and build MCP server
git clone https://github.com/tableau/tableau-mcp.git 
# Set up MCP server environment (create .env file with Tableau credentials)
# Note: MCP server has its own configuration requirements
npm install
npm run build


```

3. **Create a dedicated user for the web application:**

```bash
sudo useradd -m -s /bin/bash tabby-user
sudo su - tabby-user
```

4. **Clone and set up the web application:**

```bash
git clone https://github.com/vizBrewer/tableau_mcp_tabby.git
cd tableau_mcp_tabby
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env_template .env
# Edit .env with your configuration
# If MCP server is on same instance, use: TABLEAU_MCP_HTTP_URL=http://localhost:3927/tableau-mcp
```

5. **Set up MCP server as a systemd service (if running on same instance):**

Create `/etc/systemd/system/tableau-mcp.service`:

```ini
[Unit]
Description=Tableau MCP Server
After=network.target

[Service]
Type=simple
User=tabby-user
WorkingDirectory=/opt/tableau-mcp
ExecStart=/usr/bin/node build/index.js serve:http
Restart=always
Environment=NODE_ENV=production

[Install]
WantedBy=multi-user.target
```

Enable and start the MCP server:

```bash
sudo systemctl daemon-reload
sudo systemctl enable tableau-mcp
sudo systemctl start tableau-mcp
sudo systemctl status tableau-mcp
```

6. **Create systemd service file for web application:**

Create `/etc/systemd/system/tabby.service`:

```ini
[Unit]
Description=Tableau Chatbot
After=network.target tableau-mcp.service

[Service]
User=tabby-user
WorkingDirectory=/home/tabby-user/tableau_mcp_tabby
ExecStart=/home/tabby-user/tableau_mcp_tabby/venv/bin/gunicorn \
          --workers 1 \
          --threads 4 \
          --worker-class uvicorn.workers.UvicornWorker \
          --bind 0.0.0.0:8000 \
          --worker-connections 1000 \
          web_app:app
Restart=always

[Install]
WantedBy=multi-user.target
```

7. **Enable and start the web application service:**

```bash
sudo systemctl daemon-reload
sudo systemctl enable tabby
sudo systemctl start tabby
sudo systemctl status tabby
```

8. **View logs:**

```bash
# Web application logs
sudo journalctl -u tabby -f

# MCP server logs (if running on same instance)
sudo journalctl -u tableau-mcp -f
```

**Important Notes:**
- The web application service uses `--workers 1` because session state is stored in-memory. For multi-worker support, you would need to implement shared session storage (Redis, SQLite, etc.).
- If running both services on the same instance, ensure the MCP server starts before the web application (service dependency is configured in the systemd unit files).
- Adjust instance size based on expected load - both services running together will require more CPU and memory.
- If MCP server is on a different instance, remove `tableau-mcp.service` from the `After=` line in `tabby.service` and configure the appropriate network URL in `.env`.

### Dashboard Extension

1. Run the web app (above)
2. Open Tableau Desktop/Server
3. Create or open a dashboard
4. Add an Extension object
5. Choose "Local Extension" and select `dashboard_extension/tableau_langchain.trex`

## 💬 Example Queries

Try these natural language questions:

- "Show me the top 10 customers by sales"
- "What are the sales trends over the last 12 months?"
- "Which regions have negative profit?"
- "Compare Q1 vs Q2 performance"
- "Find outliers in the customer data"

## 🔧 Advanced Features

### Streaming Response Architecture

The application uses Server-Sent Events (SSE) to stream AI agent thoughts:

- **Backend**: FastAPI with streaming endpoints
- **Frontend**: JavaScript EventSource for real-time updates  
- **Agent**: LangGraph with custom streaming handlers

### Model Provider Abstraction

The application uses a flexible model provider system (`utilities/model_provider.py`) that makes it easy to add new LLM providers:

- **Extensible Design**: Add new providers by implementing a `_get_<provider>_llm()` function
- **Environment-based Configuration**: All provider settings managed via environment variables
- **Lazy Loading**: Provider libraries only imported when that provider is selected

### Error Handling Improvements

Enhanced error handling for common Tableau MCP issues:

- Schema validation errors
- Authentication timeouts (401 errors)
- Improved query parameter validation
- Provider-specific error messages

### Custom Styling

- Animated thinking indicators
- Cat favicon integration
- Responsive design with mobile support
- Smooth transitions between thinking steps and results

## 📁 Project Structure

```
tableau_mcp_tabby/
├── web_app.py              # Main FastAPI application
├── dashboard_app.py        # Dashboard extension version
├── static/                 # Frontend assets
│   ├── index.html         # Main UI
│   ├── script.js          # Streaming chat logic with SSE
│   ├── style.css          # Custom styling
│   └── favicon.ico        # Cat favicon 🐱
├── utilities/             
│   ├── chat.py            # Streaming response handlers
│   ├── prompt.py          # Agent system prompts and instructions
│   ├── model_provider.py  # LLM provider abstraction and initialization
│   ├── oauth_client.py    # Hosted-MCP OAuth 2.1 (PKCE) + Client ID Metadata Document
│   ├── token_store.py     # Signed-cookie sessions + persisted per-user OAuth tokens
│   ├── mcp_session.py     # Per-user MCP connection + bearer auth + agent builder
│   └── logging_config.py  # Logging setup and configuration
├── dashboard_extension/   # Tableau extension files
│   └── tableau_langchain.trex  # Extension manifest
├── .env_template          # Environment variable template
├── requirements.txt       # Python dependencies
└── .logs/                 # Application logs (auto-created)
    ├── web_app.log        # Application logs
    └── agent_trace.jsonl  # Agent execution traces (if FileCallbackHandler enabled)
```

## 🐛 Troubleshooting

### Common Issues

**401 Authentication Errors (local mode):**
- Verify the Tableau MCP server is running and accessible at the configured URL
- Check that the MCP server has valid Tableau credentials configured
- Ensure Direct Trust with Connected Apps authentication is properly set up

**Hosted mode (`mcp.tableau.com`) sign-in / 401 / 403:**
- **Can't reach sign-in / redirect fails:** `APP_BASE_URL` must be a public HTTPS URL Tableau can reach (tunnel or deployed host). Confirm `${APP_BASE_URL}/oauth/client-metadata.json` loads in a browser.
- **Always re-prompted after restart:** set a stable `SESSION_COOKIE_SECRET`; confirm `config/oauth_tokens.json` is being written (it persists sessions).
- **`403 insufficient_scope / Missing required scopes`:** the hosted MCP requires its full advertised scope set — leave `OAUTH_SCOPES` unset so the app requests all of them, and re-sign-in to mint a new token.
- **`401 invalid_token`:** the access token is expired/not yet valid at the MCP — re-sign-in; a one-off right after issuance can be transient.
- The server log (`.logs/web_app.log`) logs the granted scopes at sign-in and the response body of any MCP 4xx/5xx, which pinpoints these.

**Model Provider Initialization Errors:**
- **OpenAI**: Verify `OPENAI_API_KEY` is set and valid
- **AWS Bedrock**: 
  - Verify `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_REGION` are set
  - Ensure Bedrock is enabled in your AWS account for the specified region
  - Check that your AWS credentials have `bedrock:InvokeModel` permissions
  - Verify the model ID matches a Bedrock-available model in your region

**Schema Validation Errors:**
- The app includes improved error handling for invalid Tableau functions
- Check the logs in `.logs/web_app.log` for detailed error information
- Review the agent's query attempts in `.logs/agent_trace.jsonl` (if FileCallbackHandler enabled)

**Streaming Not Working:**
- Ensure you're using a modern browser with EventSource support
- Check browser console for JavaScript errors
- Verify the `/chat/stream` endpoint is accessible
- Check that the MCP server is running before starting the web app

**Callback Handler Warnings:**
- If you see `FileCallbackHandler without a context manager` warnings, ensure you're using the latest version
- The application now properly manages callback handlers as context managers

**Service Won't Start (systemd):**
- Verify the `tabby-user` exists and has correct permissions
- Check that the virtual environment path is correct in `tabby.service`
- Ensure all dependencies are installed in the virtual environment
- Verify the working directory path matches your deployment location

## 🤝 Contributing

Contributions welcome! This project builds on the excellent foundation from The Information Lab. Please:

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Add tests if applicable
5. Submit a pull request

## 📄 License

MIT License - see [LICENSE](LICENSE) file for details.

## 🙏 Acknowledgments

- **[Will Sutton](https://github.com/wjsutton)** and **[The Information Lab](https://github.com/TheInformationLab)** for the original [tableau_mcp_starter_kit](https://github.com/TheInformationLab/tableau_mcp_starter_kit)
- **[Tableau MCP Team](https://github.com/tableau/tableau-mcp)** for the core MCP implementation
- **[LangChain](https://langchain.com/)** for the AI framework
- **[Tableau](https://tableau.com/)** for the analytics platform

## 🔗 Related Projects

- [Tableau MCP](https://github.com/tableau/tableau-mcp) - Core MCP server
- [Original Starter Kit](https://github.com/TheInformationLab/tableau_mcp_starter_kit) - Foundation project
- [Tableau MCP Experimental](https://github.com/wjsutton/tableau-mcp-experimental) - Advanced MCP tools

---

**⭐ If this project helps you analyze data more effectively, please give it a star!**

*Made with 🐱 and ☕ for the Tableau community*
