"""HTTP route modules for the API.

Each module here defines an ``APIRouter`` that the application entrypoint
(``app.main``) includes. Keeping routes in their own package keeps the
entrypoint small and lets each feature's endpoints live together.
"""
