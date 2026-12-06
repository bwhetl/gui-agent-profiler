# Omni / Diffusion MCP Tooling

Exposes self-hosted `vLLM-Omni` image generation and editing models (`Qwen-Image-2.1-Turbo`, `Z-Image-Turbo`, `MiniMax H3-Image`) as lightweight MCP tools for multimodal agents.

## Design Principle

- **Disk-backed outputs, compact receipts**: Generated images are written directly to `output_path`, and the MCP tool returns only `{output_path, width, height, bytes, elapsed_ms, model, stage_timings}` so multi-megabyte Base64 images never pollute the planner context.

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `OMNI_BASE_URL` | `http://127.0.0.1:8000` | vLLM-Omni OpenAI-compatible HTTP endpoint |
| `OMNI_MODEL` | `Qwen-Image-2.1-Turbo` | Default image generation / editing model name |
| `OMNI_API_KEY` | *(empty)* | Optional Bearer token |
| `OMNI_OUTPUT_DIR` | `./omni_outputs` | Default directory when `output_path` is omitted |

## Launch MCP Server

```bash
python -m omni_tools.mcp_server --base-url http://127.0.0.1:8000 --model Qwen-Image-2.1-Turbo
```
