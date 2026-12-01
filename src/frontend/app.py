"""Gradio transport for the independent legal workspace."""

import gradio as gr

from src.core.config import settings
from src.frontend.workspace import FILES, initial_workspace, workspace_script
from src.legal.catalog import SWEDEN
from src.services.legal_research import ask_question, research


def build_app() -> gr.Blocks:
    concurrency = settings.SFS_RESEARCH_CONCURRENCY if settings.SFS_HYBRID_SEARCH else 1
    if not 1 <= concurrency <= 4:
        raise ValueError("SFS_RESEARCH_CONCURRENCY must be between 1 and 4")
    with gr.Blocks(
        title="Swedish Tax Bench", theme=gr.themes.Soft(),
        css_paths=FILES / "law.css", js=workspace_script(), analytics_enabled=False,
    ) as demo:
        gr.HTML(initial_workspace(), elem_classes="bench-host", container=False, padding=False)
        # Keep the previous endpoint for benchmark clients. The browser uses research.
        question = gr.Textbox(visible=False)
        language = gr.Textbox(value="en", visible=False)
        jurisdiction = gr.Textbox(value=SWEDEN.code, visible=False)
        payload = gr.JSON(visible=False)
        old_answer = gr.Markdown(visible=False)
        old_status = gr.Markdown(visible=False)
        gr.Button(visible=False).click(
            research, inputs=[question, language, jurisdiction], outputs=[payload],
            api_name="research_in_scope", concurrency_id="research", concurrency_limit=concurrency,
        )
        gr.Button(visible=False).click(
            lambda query, locale: research(query, locale), inputs=[question, language], outputs=[payload],
            api_name="research", show_api=False, concurrency_id="research", concurrency_limit=concurrency,
        )
        gr.Button(visible=False).click(
            ask_question, inputs=question, outputs=[old_answer, old_status], show_api=False,
            concurrency_id="research", concurrency_limit=concurrency,
        )
    return demo.queue(max_size=32)
