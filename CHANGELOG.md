# Changelog

## Unreleased

### Added
- Container deployment, image publishing, and conservative GHCR retention
- Optional trusted-proxy authentication and request-header diagnostics
- Initial setup of website
- Resource grid and list views with shared filtering and navigation controls
- API endpoints for interacting with metadata cards
- Type-specific metadata profiles for MCP servers, agents, and skills
- Registration and editing forms for shared, ownership, and type-specific metadata

### Changed
- Replaced the legacy single-page resource registration form with the draft-backed registration wizard
- Configure deployment hosts and debug mode through the environment
- Removed edit/delete buttons from list view
- Updated shared card metadata, validation, permissions, and admin support
- Centralized card profile persistence and management authorization across HTML and API flows
- Refactored card writes and type-specific registration handling into reusable adapters
- Updated directory and detail pages to present shared and type-specific metadata

### Fixed
- Enforce nonempty maintainer emails and serve collected static assets in production
