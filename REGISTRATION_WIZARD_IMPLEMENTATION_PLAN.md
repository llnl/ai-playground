# Registration wizard implementation plan

## Goal

Replace the current single-page card registration form with a consistent,
session-backed wizard for Agent, MCP Server, Skill, and Marketplace cards. Keep
all database writes deferred until the user reviews and confirms the complete
resource.

The visual direction is captured in `docs/mockups/` and must remain available
for implementation and design review.

## Intended flows

### Agent, MCP Server, and Skill

1. Basic Information
2. `[Resource Type] Details`
3. Ownership & Contacts
4. Version & Documentation
5. Domains & Tags
6. Review & Create

### Marketplace

1. Basic Information
2. Marketplace Details
3. Components
4. Ownership & Contacts
5. Version & Documentation
6. Domains & Tags
7. Review & Create

Basic Information must require an explicit resource-type selection. No type
should be selected by default.

## Recommended architecture

### Server-side draft

Use a server-side draft model or a carefully versioned signed-session contract.
A draft model is preferable because it supports larger definitions, expiry,
resume behavior, ownership, and future file uploads without cookie-size limits.

Store validated section values separately:

- Shared basic metadata
- Type-specific profile metadata
- Ownership contacts
- Version and documentation metadata
- Domain and tags
- Marketplace existing-card links
- Marketplace new-component definitions

Do not create `Cards`, profile, or membership rows before final confirmation.

### Wizard service

Create a wizard coordinator outside `views.py` that defines:

- Ordered steps for each resource type
- Step prerequisites
- Form construction and validation
- Draft serialization/deserialization
- Back/forward navigation
- Review summaries
- Final translation to the interface-neutral write-adapter contract

The view should dispatch by step and should not contain resource-type condition
chains. Continue using `write_adapters.py` for final persistence.

### Clickable step navigation

Render the progress indicator at the top of every wizard page as a set of
clickable step buttons, not merely passive numbered labels. Users should be able
to move backward and forward among steps they are currently allowed to visit.

Navigation rules:

- Completed steps are always clickable and return to the preserved values for
  that section.
- The current step is identified with `aria-current="step"` and is not an
  unnecessary navigation target.
- A future step becomes clickable only after all of its prerequisite steps have
  validated successfully.
- Clicking another step must validate and save changes on the current page
  before navigating. If validation fails, remain on the current step and show
  its errors rather than discarding edits.
- Steps that are not yet available should be visibly disabled and should not be
  keyboard-focusable as links or buttons.
- Marketplace Components should appear in the navigation only for Marketplace
  drafts.
- If the resource type changes, regenerate the available steps and require
  confirmation before discarding incompatible type-specific or component data.

The no-JavaScript fallback should provide equivalent **Back** and **Continue**
submit controls. JavaScript may improve the step-button interaction, but the
server remains responsible for validation, authorization, and determining which
steps are available.

### Forms

Introduce focused forms for shared sections rather than rendering selected
fields from the full `CardForm`:

- `RegistrationBasicForm`
- `RegistrationOwnershipFormSet`
- `RegistrationVersionDocumentationForm`
- `RegistrationDiscoveryForm`
- Existing profile forms for the type-details step

Retain MCP tool rows as a related formset on MCP Server Details.

### Marketplace component composer

The Components step should show one unified ordered list with two actions:

- **Link existing component**
- **Define new component**

Use accessible dialogs for focused actions without navigating away. Dialog
submissions must be independent of the main existing-component form so an empty
selector cannot block defining a new component.

Each summary row should show:

- Link existing or create new
- Resource type and name
- Role
- Required or optional state
- Display order
- Edit and remove actions

New-component definitions must include complete shared and matching profile
metadata. They remain drafts until final confirmation.

### Review and final creation

Review should summarize every section and provide edit links back to each step.
Marketplace review must clearly separate:

- Existing cards that will be linked
- New cards that will be created
- Ownership contacts inherited by new cards
- Relationship order, role, and required state

Final confirmation calls the shared write adapter once. Any validation or write
failure must roll back the marketplace, new components, profiles, and
memberships.

## URL shape

Use stable, explicit routes such as:

```text
/apps/cards/create/basic/
/apps/cards/create/details/
/apps/cards/create/components/       # Marketplace only
/apps/cards/create/ownership/
/apps/cards/create/version/
/apps/cards/create/discovery/
/apps/cards/create/review/
```

Dialog actions may use dedicated POST endpoints, but successful and invalid
responses should render or redirect back to the owning wizard step.

## Validation and lifecycle rules

- Enforce step prerequisites server-side; do not trust URL navigation order.
- Revalidate the complete draft before final creation.
- Expire abandoned drafts and provide an explicit cancel/discard action.
- Clear the draft only after successful creation or explicit discard.
- Preserve entered values and errors on every failed step.
- Prevent another user from reading or modifying a draft.
- Continue to block duplicate marketplace memberships and unsupported component
  types.
- Existing linked cards must never be modified by marketplace submission.

## Accessibility

- Identify the current step with text and `aria-current="step"`.
- Keep step names visible; do not rely only on numbered circles.
- Implement available step indicators as semantic links or buttons with clear
  accessible names, visible focus states, and keyboard operation.
- Mark unavailable future steps with a disabled visual state and explanatory
  text for screen-reader users.
- Move focus to the first error after failed validation.
- Trap focus in component dialogs and restore it to the trigger on close.
- Support the complete flow without JavaScript through normal pages or fallback
  submit actions.
- Announce added, edited, reordered, and removed component drafts.

## Testing plan

### Shared wizard

- No resource type is selected initially.
- Every type follows the correct ordered steps.
- Completed and available step buttons navigate directly to the requested page.
- Unavailable future-step buttons cannot bypass prerequisite validation.
- A step-button navigation attempt with invalid current values remains on the
  current page and preserves its errors and entered values.
- Direct access to a later step redirects to the earliest incomplete step.
- Back navigation restores validated values.
- Invalid fields stay on the current step and preserve input.
- No records exist before final confirmation.
- Final confirmation creates exactly one matching profile.

### Type-specific details

- Agent, MCP Server, Skill, and Marketplace forms render on the correct step.
- MCP tools survive forward/back navigation and validation errors.
- Changing resource type invalidates incompatible profile and component drafts
  only after explicit confirmation.

### Marketplace components

- Existing cards can be linked, edited, reordered, and removed.
- Missing Agent, MCP Server, and Skill definitions can be added in dialogs.
- Define-new works when no existing card has been selected.
- Invalid dialog submissions reopen with errors and preserve input.
- Duplicate and unsupported components are rejected.
- Review distinguishes links from creations.
- Final failure rolls back every new record.

### Permissions and security

- Drafts are user-scoped.
- Linking does not grant component edit permissions.
- Existing card visibility rules constrain component search.
- CSRF protection applies to every step and dialog action.

## Delivery sequence

1. Draft storage and behavior-preserving shared wizard framework.
2. Agent, MCP Server, and Skill steps plus review creation.
3. Marketplace Details and existing-component composer.
4. New-component dialogs and atomic marketplace confirmation.
5. Accessibility, responsive styling, expiry, and end-to-end tests.

## Acceptance criteria

The task is complete when all four card types use the intended wizard, values
survive navigation and validation, Marketplace supports existing and missing
components in one composer, review accurately previews all writes, and no
database records are created before one final atomic confirmation.
