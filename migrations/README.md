# Database migrations

The MVP creates tables automatically on startup for zero-setup local preview. The canonical schema is defined in `backend/app/models.py`. PostgreSQL deployments should run the application against the configured `DATABASE_URL`; a later migration increment will add Alembic revision management before production promotion.

This directory is retained as the migration boundary and documents the current limitation honestly: versioned Alembic revisions are not yet implemented in Phase 1.
