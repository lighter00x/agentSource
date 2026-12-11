from __future__ import annotations

import asyncio
import logging

from drugpaper.documents.figure_classification.service import FigureClassificationService

logger = logging.getLogger(__name__)


async def work(service: FigureClassificationService) -> None:
    """Database jobs survive shutdown. Live leases cannot be claimed by another worker."""
    while True:
        try:
            found = await service.process_one()
            if not found:
                await asyncio.sleep(2)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("classification worker failed; persisted work will be retried")
            await asyncio.sleep(2)
