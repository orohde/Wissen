"""What Wissen! adds to the shared AI settings: which areas never go to the AI, and the inbox."""

# no "from __future__ import annotations": the settings file is checked against these types

from dataclasses import dataclass

from pydantic import Field

from fundament import ai


@dataclass
class AIConfig(ai.AIConfig):
    inbox_auto: bool = False      # suggest a place for every new file in the inbox by itself


class AIChange(ai.AIChange):
    excluded_areas: list[str] | None = Field(None, description="areas whose documents are never sent to the AI")
    inbox_auto: bool | None = None
