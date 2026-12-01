"""Compatibility imports for the cloud lifecycle API."""

from weaviate_cli.cloud import (
    FREE_TIER_LIMITS,
    FREE_TIER_LIMITS_SUMMARY,
    WCLOUD_ASSETS,
    WCLOUD_VERSION,
    CloudManager,
    CommandResult,
    default_wcloud_cache_dir,
    detect_platform,
    extract_cluster_credentials,
)

__all__ = [
    "FREE_TIER_LIMITS",
    "FREE_TIER_LIMITS_SUMMARY",
    "WCLOUD_ASSETS",
    "WCLOUD_VERSION",
    "CloudManager",
    "CommandResult",
    "default_wcloud_cache_dir",
    "detect_platform",
    "extract_cluster_credentials",
]
