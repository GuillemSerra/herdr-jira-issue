from unittest import mock

import jira_view


def known_projects(test, *keys: str) -> set[str]:
    patcher = mock.patch.object(jira_view, "PROJECTS", set(keys))
    test.addCleanup(patcher.stop)
    return patcher.start()
