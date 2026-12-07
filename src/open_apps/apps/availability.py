"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""
"""Which apps a run serves -- the one place that decides.

Files is the one app that can never be absent (``require_files``); the shop
is the only one that can. Two independent things switch the shop off:

* ``apps.onlineshop.enable=False`` -- hidden on purpose;
* a ``content`` pack with no products, inline or by ``catalog``
  (``apps/onlineshop/content=default``)
  -- nothing to sell, so it is absent rather than an empty storefront.

Either way its routes are not registered, so anything that lists apps (start
page tiles, the desktop dock and pins, screenshot routes) and anything that
runs against the shop (an agent task) has to agree on the answer. They all ask
here instead of re-deriving it, which is how the desktop shell came to pin a
shop the classic grid had already hidden.

Reads the config only. Importing ``open_apps.apps.onlineshop_app`` would build
the shop's FastHTML app as a side effect, which every caller here is trying to
avoid.
"""

from omegaconf import OmegaConf


def require_files(apps_cfg) -> None:
    """Refuse a config without the Files app.

    Other apps depend on it: the bank saves statements into it, the shop saves
    a receipt at every checkout, and the code editor's workspace *is* its
    Code folder. A purchase task scores the receipt, so a run without Files
    can't pass one however well the agent shops -- it would read as a model
    failure. Checked before an agent run starts and again when the apps are
    set up, so removing it (``~apps/files``) fails at once, with this reason.
    """
    if getattr(apps_cfg, "files", None) is None:
        raise ValueError(
            "This config has no Files app (`apps.files`), and every run needs "
            "one: the bank saves statements into it, the shop saves receipts, "
            "and the code editor works in its Code folder. Drop the override "
            "that removed it (e.g. `~apps/files`)."
        )


def onlineshop_has_catalog(apps_cfg) -> bool:
    """Whether the selected ``content`` pack has any products.

    The catalog belongs to the pack, not the app: the default ``webshop`` pack
    has 999 products (named by ``catalog``, read from a JSON file -- see
    :mod:`open_apps.apps.shop_catalog`) and the chrome-only ``default`` pack
    has none.
    """
    from open_apps.apps.shop_catalog import has_products

    return has_products(getattr(apps_cfg, "onlineshop", None))


def onlineshop_unavailable_reason(apps_cfg) -> str | None:
    """Why the shop is not served, in words fit for a log line or an error.

    ``None`` means it is served.
    """
    shop_cfg = getattr(apps_cfg, "onlineshop", None)
    if shop_cfg is None:
        return "there is no `apps.onlineshop` config"
    if not shop_cfg.get("enable", True):
        return "it is disabled (`apps.onlineshop.enable=False`)"
    if not onlineshop_has_catalog(apps_cfg):
        return (
            "the selected `content` pack has no products "
            "(the default `apps/onlineshop/content=webshop` has 999)"
        )
    return None


def onlineshop_is_served(apps_cfg) -> bool:
    """Whether the shop's routes are registered: switched on and has a catalog."""
    return onlineshop_unavailable_reason(apps_cfg) is None


def task_needs_onlineshop(task_cfg) -> bool:
    """Whether a task config refers to the shop anywhere.

    Matches the app key (``target_app: onlineshop``, a ``/onlineshop`` URL),
    the state key rewards read (``online_shop``), and the classes that check
    out in the shop (``BuyWithCardTask``), anywhere in a composite. Deliberately broad: a false
    positive costs one clear error at launch, a false negative costs a whole
    agent run spent looking for an app that is not there.
    """
    if task_cfg is None:
        return False
    container = (
        OmegaConf.to_container(task_cfg, resolve=False)
        if OmegaConf.is_config(task_cfg)
        else task_cfg
    )
    text = repr(container)
    if "onlineshop" in text or "online_shop" in text:
        return True
    # A purchase task names neither -- only a SKU and a card -- but checks out
    # in the shop. Imported here: open_apps.task_apps imports this module.
    from open_apps.task_apps import TASK_CLASS_APPS

    return any(
        f".{cls}'" in text
        for cls, apps in TASK_CLASS_APPS.items()
        if "onlineshop" in apps
    )
