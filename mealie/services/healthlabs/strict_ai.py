"""One paid question with a strict answer, within the shared daily limit."""

from __future__ import annotations

from collections.abc import Callable
from typing import Self
from uuid import UUID

from httpx2 import AsyncClient
from pydantic import ConfigDict
from sqlalchemy.orm import Session

from mealie.core.config import get_app_settings
from mealie.repos.repository_factory import AllRepositories
from mealie.schema.openai._base import OpenAIBase
from mealie.services.healthlabs.nutrition_provider_budget import NutritionProviderBudget
from mealie.services.openai import OpenAIService


class StrictAnswer(OpenAIBase):
    model_config = ConfigDict(extra="forbid")

    @classmethod
    def _process_response(cls, response: str) -> Self:
        # The shared base logs invalid raw responses; a wrong answer is only counted here.
        return cls.model_validate_json(response)


class StrictAI:
    def __init__(self, session: Session, *, http_client: AsyncClient | None, should_stop: Callable[[], bool]) -> None:
        self.session = session
        self.http_client = http_client
        self.should_stop = should_stop
        self.budget = NutritionProviderBudget.from_settings(session, get_app_settings())

    async def ask[Answer: StrictAnswer](
        self, prompt: str, message: str, schema: type[Answer], *, group_id: UUID, provider, max_output_tokens: int
    ) -> Answer | None:
        """Raises OpenAIRequestRejected when the daily limit is spent. Ends the open transaction."""
        reservation = None

        def reserve(input_tokens: int, output_tokens: int) -> bool:
            nonlocal reservation
            if self.should_stop() or not self.budget.enabled:
                return False
            reservation = self.budget.reserve(input_tokens, output_tokens)
            return reservation is not None

        usage: dict[str, int] = {}
        repos = AllRepositories(self.session, group_id=group_id, household_id=None)
        service = OpenAIService(repos, http_client=self.http_client, sdk_max_retries=0)
        transport = provider.transport()
        self.session.commit()
        try:
            return await service.get_response(
                prompt,
                message,
                response_schema=schema,
                provider=transport,
                max_completion_tokens=max_output_tokens,
                request_guard=reserve,
                usage_callback=usage.update,
                disable_reasoning=True,
            )
        finally:
            if reservation is not None and usage:
                self.budget.record(reservation, usage)
