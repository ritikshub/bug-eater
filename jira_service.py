"""Thin async wrapper around the (synchronous) Atlassian Jira SDK.

Every SDK call is pushed onto a worker thread so the FastAPI/PTB event loop
never blocks on Jira network I/O.
"""

from __future__ import annotations

import asyncio
import io
import logging

from jira import JIRA

logger = logging.getLogger(__name__)


class JiraService:
    def __init__(
        self,
        server_url: str,
        user_email: str,
        api_token: str,
        project_key: str,
        issue_type: str = "Bug",
        assignee_account_id: str = "",
    ) -> None:
        self._server_url = server_url
        self._user_email = user_email
        self._api_token = api_token
        self._project_key = project_key
        self._issue_type = issue_type
        self._assignee_account_id = assignee_account_id
        self._client: JIRA | None = None

    async def connect(self) -> None:
        """Authenticate once at startup so bad credentials fail loudly and early."""
        self._client = await asyncio.to_thread(
            JIRA,
            server=self._server_url,
            basic_auth=(self._user_email, self._api_token),
        )
        logger.info(
            "Connected to Jira at %s (project %s)", self._server_url, self._project_key
        )

    async def close(self) -> None:
        if self._client is not None:
            await asyncio.to_thread(self._client.close)
            self._client = None

    async def create_bug(
        self,
        summary: str,
        description: str,
        image: io.BytesIO | None = None,
        filename: str = "screenshot.jpg",
    ) -> str:
        """Create an issue and optionally attach an in-memory image. Returns the key."""
        return await asyncio.to_thread(
            self._create_bug_sync, summary, description, image, filename
        )

    def _create_bug_sync(
        self,
        summary: str,
        description: str,
        image: io.BytesIO | None,
        filename: str,
    ) -> str:
        if self._client is None:
            raise RuntimeError("JiraService.connect() was never awaited")

        issue = self._client.create_issue(
            fields={
                "project": {"key": self._project_key},
                "summary": summary,
                "description": description,
                "issuetype": {"name": self._issue_type},
            }
        )
        logger.info("Created Jira issue %s", issue.key)

        # Assign as a follow-up call rather than a create_issue field: a bad or
        # unassignable account id then costs us the assignment, not the whole
        # bug report.
        if self._assignee_account_id:
            try:
                self._client.assign_issue(issue.key, self._assignee_account_id)
                logger.info("Assigned %s to %s", issue.key, self._assignee_account_id)
            except Exception:
                logger.exception(
                    "Could not assign %s to %s; leaving it unassigned",
                    issue.key,
                    self._assignee_account_id,
                )

        if image is not None:
            image.seek(0)
            self._client.add_attachment(
                issue=issue.key, attachment=image, filename=filename
            )
            logger.info("Attached %s to %s", filename, issue.key)

        return issue.key
