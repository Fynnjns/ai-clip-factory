# AI Clip Factory

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)
![n8n](https://img.shields.io/badge/Workflows-n8n-EA4B71?logo=n8n&logoColor=white)
![FFmpeg](https://img.shields.io/badge/Video-FFmpeg-267A30?logo=ffmpeg&logoColor=white)

Turn a long sports video into three vertical clips with timed subtitles. A Python pipeline transcribes the source locally, uses OpenAI to select highlights and plan edits, then renders the clips with FFmpeg. Two n8n workflows coordinate production and optional publishing.

**Example output** · A 36-second basketball clip can combine an opening play, a turning point and the final shot from three different timestamps. The editor uses a blurred background to keep the full court visible in a 1080 × 1920 frame.

## How it works

```mermaid
flowchart TD
    A["n8n form or trigger"] --> B["FastAPI production job"]
    B --> C["Download source and transcribe with MLX Whisper"]
    C --> D["Select highlights and plan cuts with OpenAI"]
    D --> E["Render vertical clips and subtitles with FFmpeg"]
    E --> F["n8n detects completed job"]
    F --> G["Download clips"]
    F --> H["Publishing workflow"]
    H --> I["YouTube review and reservation"]
    I --> J{"Upload allowed?"}
    J -->|Yes| K["Private YouTube upload"]
    J -->|No| L["Skip upload"]
    H --> M["Instagram review"]
    M --> N["Instagram upload request via API"]
```

| Component | Responsibility |
| --- | --- |
| [API](api.py) | Accept requests, expose job status and serve project files |
| [Pipeline](pipeline.py) | Coordinate transcription, editing and rendering |
| [Agents](agents/) | Find highlights, plan the hook, buildup and payoff, and optionally analyze frames |
| [Services](services/) | Manage budgets, subtitles, reframing, video records and publishing |
| [Production workflow](workflows/ai-clip-factory-production.json) | Check API health, start a job and poll for completion |
| [Publishing workflow](workflows/ai-clip-factory-publishing.json) | Register clips, submit review information and request uploads |

## n8n Automation Workflows

### 01 – Video Production Workflow

Automates the video production process, from submitting a YouTube URL to generating ready-to-publish vertical clips.

- Automated API health checks
- AI-powered video production
- Asynchronous job monitoring
- Error handling and timeout management
- Automatic publishing workflow integration

![Video Production Workflow](docs/screenshots/production-workflow.png)

[View Production Workflow JSON](workflows/ai-clip-factory-production.json)

---

### 02 – Social Media Publishing Workflow

Automates multi-platform content distribution through a centralized publishing pipeline.

- YouTube and Instagram integration
- Clip registration and upload reservation
- Publishing rights review
- Duplicate upload protection
- Upload tracking and error handling

![Social Media Publishing Workflow](docs/screenshots/publishing-workflow.png)

[View Publishing Workflow JSON](workflows/ai-clip-factory-publishing.json)

---

## Local setup

The original development environment uses macOS on Apple Silicon, Python 3.12 and MLX Whisper. Other platforms may require a different transcription backend. Install FFmpeg and yt-dlp and make both commands available in your shell. Install n8n separately to run the workflows.

From the repository root, create a virtual environment and install the captured dependencies.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
```

Edit the local `.env` file. Keep credentials out of Git and exported workflows.

| Variable | Value to supply |
| --- | --- |
| `OPENAI_API_KEY` | OpenAI API key for analysis and editing |
| `OPENAI_MODEL` | Model available to your API account |
| `DAILY_BUDGET_USD` | Daily spending limit in USD |
| `MONTHLY_BUDGET_USD` | Monthly spending limit in USD |
| `MAX_COST_PER_SOURCE_VIDEO_USD` | Spending limit per source video in USD |
| `CLIP_FACTORY_API_KEY` | Shared secret for the local API and n8n HTTP credential |
| `INSTAGRAM_ACCOUNT_ID` | Target Instagram account for publishing |
| `INSTAGRAM_ACCESS_TOKEN` | Access token for Instagram publishing |

Start the local API.

```bash
python -m uvicorn api:app --host 127.0.0.1 --port 8000
```

In a second terminal, check the service and open the [interactive API docs](http://127.0.0.1:8000/docs). For protected requests, use the authentication header defined in [api.py](api.py).

```bash
curl -i http://127.0.0.1:8000/health
```

## Configure n8n

Both templates are inactive and contain placeholders. Import them as new workflows. Keep existing working copies separate.

1. Import [Publishing](workflows/ai-clip-factory-publishing.json) first. Select your YouTube OAuth2 credential in **Upload a video**. For a standalone manual run, replace `YOUR_PROJECT_NAME` in **Get Project Details** with an existing project.
2. Import [Production](workflows/ai-clip-factory-production.json). In **Start Publishing**, select the imported Publishing workflow in place of `YOUR_PUBLISHING_WORKFLOW_ID`.
3. In both workflows, assign your n8n HTTP Header Auth credential to the API requests. Use the header expected by the Python API and the value of `CLIP_FACTORY_API_KEY`.
4. Check the API address in all HTTP nodes, including expressions. The exports use `http://host.docker.internal:8000` for Docker Desktop. If n8n runs directly on the same Mac, use `http://127.0.0.1:8000`. Run **Health Check** from n8n to verify connectivity.
5. Set a unique form path in **Youtube Link** instead of `your-form-path`. For a manual run without the form, replace `YOUR_VIDEO_ID` in **Generate Clips** with a video ID you have permission to use.

### First run

**Disconnect the link from Job Completed to Start Publishing before testing.** Keep the Split Clips branch connected. The original template starts both branches when a job completes. YouTube is configured for private uploads. Instagram can publish to the connected account.

Submit a short authorized video through the form. The default form path requests three clips. The workflow waits 10 seconds between status checks and stops retrying queued or running jobs after 30 minutes. Check the downloaded clips for framing, subtitle timing and clean cuts.

Before reconnecting publishing, verify permissions and backend review behavior. The form passes a positive rights flag only when the checkbox is selected and the trimmed notes contain at least ten characters. The Instagram branch sends its upload request directly after review. Verify that the API rejects unapproved requests.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| The API works in a terminal but n8n cannot reach it | Test the configured host from the n8n runtime and check the API bind address |
| HTTP 401 or 403 | Compare the credential header name and value with the API configuration |
| The publishing workflow cannot be found | Select the imported workflow again in **Start Publishing** |
| A YouTube error is missing from the registry | Inspect **Save Upload Error**. The supplied export has an unusual `=json{{` prefix in the body mode field. Verify JSON mode and the request body before relying on failure reporting. |

## Development notes

- The local setup uses one production job at a time. Visual analysis and dynamic effects were disabled in the initial sports workflow.
- Whisper runs locally. OpenAI analysis can send transcript content to an external service and incur charges.
- Source media, generated clips, transcripts, local databases and credentials are excluded from Git. The repository includes the [publishing registry test](test_publishing_registry.py).
- The templates cover YouTube and Instagram. TikTok uploads are manual.
