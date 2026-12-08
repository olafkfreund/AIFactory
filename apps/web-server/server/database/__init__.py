"""
Database package for AIFactory multi-user system.

Provides SQLAlchemy 2.x async models and engine configuration
backed by SQLite (aiosqlite) with WAL mode for concurrent access.
"""

from .engine import get_db, init_db
from .models import (
    ApiKey,
    AuditLog,
    Base,
    EmailAccount,
    GitCredential,
    HandbackReceipt,
    JobState,
    LLMEndpoint,
    Organization,
    OrgMember,
    Project,
    ProjectRepository,
    ProjectSettings,
    Task,
    Team,
    TeamMembership,
    TrustedContract,
    User,
)

__all__ = [
    # Engine
    "init_db",
    "get_db",
    # Models
    "Base",
    "User",
    "Organization",
    "OrgMember",
    "Project",
    "ProjectRepository",
    "Team",
    "TeamMembership",
    "Task",
    "ApiKey",
    "AuditLog",
    "EmailAccount",
    "GitCredential",
    "JobState",
    "TrustedContract",
    "HandbackReceipt",
    "ProjectSettings",
    "LLMEndpoint",
]
