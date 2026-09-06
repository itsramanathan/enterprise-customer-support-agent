"""Strategy: FixedWindowChunkingStrategy (ADR 0004 default), made real
against `ports.knowledge_ingestion.ChunkingStrategy.chunk(text, options)
-> list[str]` (`docs/specs/phase2-contracts.md` §2, TASK-0004 c1-2). The
previous stub took only `text` and returned a canned `ChunkingOptions`
instead of consuming one — see git history for that version.

Windowing: `step = options.window_size - options.overlap`, clamped to a
minimum of 1 char so a caller-misconfigured overlap >= window_size can
never produce a zero/negative step (which would loop forever). Empty
text -> `[]`. Text shorter than or equal to the window -> exactly one
chunk (the whole text). Otherwise slides a `window_size`-char window
forward by `step` chars each time; the final chunk may be shorter than
`window_size` (whatever's left of the text) and is still emitted — "no
chunk is ever empty" (see the test file) because the loop only emits a
non-empty slice and stops once the previous slice already reached the
end of the text.
"""
from __future__ import annotations

from enterprise_support_agent.domain.knowledge import ChunkingOptions
from enterprise_support_agent.trace import emit


class FixedWindowChunkingStrategy:
    def __init__(self, *, trace_id: str, session_id: str) -> None:
        self._trace_id = trace_id
        self._session_id = session_id

    def chunk(self, text: str, options: ChunkingOptions) -> list[str]:
        chunks: list[str] = []
        if text:
            window = options.window_size
            step = max(window - options.overlap, 1)
            start = 0
            text_len = len(text)
            while start < text_len:
                piece = text[start : start + window]
                if piece:
                    chunks.append(piece)
                if start + window >= text_len:
                    break
                start += step

        emit(
            "knowledge",
            "chunk",
            None,
            f"produced {len(chunks)} chunk(s) via {options.strategy_name} "
            f"(window={options.window_size}, overlap={options.overlap})",
            session_id=self._session_id,
            trace_id=self._trace_id,
        )
        return chunks
