"""UI package facade.

The original monolithic ``ui.py`` has been split by responsibility:

- :mod:`dyops.ui_common` - shared widgets (status labels, nav icons, log panel, ...)
- :mod:`dyops.ui_overview` - overview dashboard page
- :mod:`dyops.ui_comment` - comment collection page
- :mod:`dyops.ui_video` - video collection page
- :mod:`dyops.ui_accounts` - account management page
- :mod:`dyops.ui_private_message` - private-message task and template pages
- :mod:`dyops.ui_main` - the ``MainWindow`` shell wiring everything together

This module re-exports the public names so existing imports such as
``from dyops.ui import MainWindow, CollectionLogPanel`` keep working.
"""

from __future__ import annotations

from .ui_common import (
    CollectionLogPanel,
    PlaceholderPage,
    STATUS_COLORS,
    STATUS_LABELS,
    navigation_icon,
    show_floating_toast,
)
from .ui_accounts import AccountsPage
from .ui_auto_reply import AutoReplyPage, AutoReplyConfigDialog
from .ui_comment import CommentCollectionPage
from .ui_live import LivePage
from .ui_main import MainWindow
from .ui_nurture import NurturePage, NurtureConfigDialog
from .ui_overview import OverviewPage
from .ui_private_message import PrivateMessageContentPage, PrivateMessagePage
from .ui_video import VideoCollectionPage

__all__ = [
    "AccountsPage",
    "AutoReplyConfigDialog",
    "AutoReplyPage",
    "CollectionLogPanel",
    "CommentCollectionPage",
    "LivePage",
    "MainWindow",
    "NurtureConfigDialog",
    "NurturePage",
    "OverviewPage",
    "PlaceholderPage",
    "PrivateMessageContentPage",
    "PrivateMessagePage",
    "STATUS_COLORS",
    "STATUS_LABELS",
    "VideoCollectionPage",
    "navigation_icon",
    "show_floating_toast",
]
