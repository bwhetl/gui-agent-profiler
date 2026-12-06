"""MCP stdio server exposing vLLM-Omni image generation & editing tools."""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

from jsonschema import validate
from mcp.server import Server
from mcp.server.stdio import stdio_server
import mcp.types as types

from omni_tools.client import OmniImageClient

VERSION = "0.1.0"

GENERATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "prompt": {"type": "string", "minLength": 1},
        "size": {"type": "string", "pattern": r"^\d+x\d+$", "default": "1024x1024"},
        "steps": {"type": "integer", "minimum": 1, "maximum": 100, "default": 8},
        "seed": {"type": "integer"},
        "output_path": {"type": "string"},
        "model": {"type": "string"},
        "negative_prompt": {"type": "string"},
        "guidance_scale": {"type": "number"},
    },
    "required": ["prompt"],
    "additionalProperties": False,
}

EDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "prompt": {"type": "string", "minLength": 1},
        "ref_images": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "string", "minLength": 1},
        },
        "size": {"type": "string", "pattern": r"^\d+x\d+$", "default": "1024x1024"},
        "strength": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "steps": {"type": "integer", "minimum": 1, "maximum": 100, "default": 8},
        "seed": {"type": "integer"},
        "output_path": {"type": "string"},
        "model": {"type": "string"},
        "transport": {"type": "string", "enum": ["multipart", "json"], "default": "multipart"},
    },
    "required": ["prompt", "ref_images"],
    "additionalProperties": False,
}

TOOLS = [
    {
        "name": "omni_generate_image",
        "description": (
            "Generate an image using a self-hosted vLLM-Omni Diffusion server. "
            "Saves the image to disk and returns compact JSON metadata (output_path, dimensions, elapsed_ms) "
            "without embedding Base64 bytes into conversation history."
        ),
        "inputSchema": GENERATE_SCHEMA,
    },
    {
        "name": "omni_edit_image",
        "description": (
            "Edit one or more reference images using a self-hosted vLLM-Omni Diffusion server. "
            "Saves the resulting image to disk and returns compact JSON metadata."
        ),
        "inputSchema": EDIT_SCHEMA,
    },
]


def dispatch_tool(client: OmniImageClient, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    spec = next((t for t in TOOLS if t["name"] == name), None)
    if spec is None:
        raise ValueError(f"Unknown tool: {name}")
    validate(arguments, spec["inputSchema"])
    if name == "omni_generate_image":
        return client.generate_image(**arguments)
    if name == "omni_edit_image":
        return client.edit_image(**arguments)
    raise ValueError(f"Unhandled tool: {name}")


async def serve(client: OmniImageClient) -> None:
    async def list_tools(context: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    **spec,
                    annotations=types.ToolAnnotations(
                        readOnlyHint=False,
                        destructiveHint=False,
                        openWorldHint=True,
                    ),
                )
                for spec in TOOLS
            ]
        )

    async def call_tool(context: Any, params: Any) -> types.CallToolResult:
        try:
            arguments = dict(params.arguments or {})
            result = await asyncio.to_thread(dispatch_tool, client, params.name, arguments)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
            )
        except Exception as exc:
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=str(exc))],
                isError=True,
            )

    server = Server(
        "omni-image-mcp",
        version=VERSION,
        instructions="Generate or edit images via vLLM-Omni; inspect saved output_path or open via Windows MCP.",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        get_tool_input_schema=lambda name: next((t["inputSchema"] for t in TOOLS if t["name"] == name), None),
    )
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=None, help="vLLM-Omni base URL (default: $OMNI_BASE_URL)")
    parser.add_argument("--model", default=None, help="Model name (default: $OMNI_MODEL)")
    parser.add_argument("--output-dir", default=None, help="Default output directory (default: $OMNI_OUTPUT_DIR)")
    args = parser.parse_args(argv)
    client = OmniImageClient(base_url=args.base_url, model=args.model, output_dir=args.output_dir)
    asyncio.run(serve(client))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
