"""Platform publishing integrations.

Today every platform is MANUAL: a person posts the approved content and records the published URL or uploads proof.
The registry below is where official integrations (Meta Graph API for Instagram/Facebook, LinkedIn Marketing API, YouTube Data API) plug in later.
NOTHING in the ERP may say content was auto-published unless a publisher reports configured() AND publish() actually succeeds.
"""
from django.conf import settings


class NotConfigured(Exception):
    pass


class Publisher:
    name = "Manual"
    automatic = False

    def configured(self):
        return False

    def publish(self, content, when):  # pragma: no cover - interface
        raise NotConfigured(f"{self.name} automatic publishing is not configured. Publish manually and record the URL or proof.")


class ManualPublisher(Publisher):
    name = "Manual publishing"


class MetaGraphPublisher(Publisher):
    """Placeholder for the official Meta Graph API (Instagram + Facebook). Needs META_GRAPH_ACCESS_TOKEN and page/account ids in settings."""

    name = "Meta Graph API"
    automatic = True

    def configured(self):
        return bool(getattr(settings, "META_GRAPH_ACCESS_TOKEN", "") and getattr(settings, "META_GRAPH_PAGE_ID", ""))

    def publish(self, content, when):
        raise NotConfigured("Meta Graph API publishing is not implemented/authenticated in this installation.")


REGISTRY = {"INSTAGRAM": MetaGraphPublisher(), "FACEBOOK": MetaGraphPublisher()}
DEFAULT = ManualPublisher()


def publisher_for(platform):
    return REGISTRY.get(platform, DEFAULT)


def integration_status(platform):
    p = publisher_for(platform)
    return {"name": p.name, "automatic": p.automatic, "configured": p.configured(), "label": "API connected" if p.configured() else "Manual publishing (API not connected)"}
