# Reckon CRM: what exists, and what the voice agent needs

Direction decided by the owner: the voice agent is a standalone app with its own CRM data and pages (built, see README); Frappe and Salesforce become systems it is connected to afterwards. That makes the sections below a mapping for a **sync**, not for how the agent reads data. Status: the Frappe sync is built (`agent/sync/frappe.py`, see the README); this file records why it maps as it does. Not yet tried against a running site. The assumed Reckon adapter (`agent/crm/reckon.py`) is unchanged. Reckon CRM is a field-sales CRM, and the agent's customer-service features have no matching records in it. How to map them is the owner's call (plan, open decision 2).

Source read (read only, nothing run, no site contacted): `D:\zakir\FrapeeProject\reckon_crm` (app `reckon_crm`, "Field sales extensions for Frappe CRM"; `AGENTS.md` says to build on CRM Lead, CRM Deal, CRM Organization and Contact, and never to fork upstream CRM).

## What Reckon CRM has
| Area | Records |
|---|---|
| People and companies | Contact, CRM Organization, CRM Lead (`mobile_no`, `phone`, `email`, `status`, `lead_owner`), CRM Deal (`mobile_no`, `status`, `deal_owner`, `contact`) |
| Activity | CRM Call Log (`id`, `from`, `to`, `type`, `status`, `start_time`, `end_time`, `duration`, `recording_url`, `caller`, `receiver`, `telephony_medium`, `reference_doctype`, `reference_docname`), CRM Task (`title`, `status`, `priority`, `due_date`, `assigned_to`, `reference_doctype`, `reference_docname`), FCRM Note |
| Field sales (Reckon's own) | CRM Field Visit (scheduled, check-in), CRM Customer Location |
| API | Frappe's standard REST (`/api/resource/<DocType>`) plus whitelisted methods under `reckon_crm.api` (visits, team, geo, settings, copilot) |

## What the voice agent calls, and the nearest match
| Agent need (`CrmAdapter`) | In Reckon CRM | Gap |
|---|---|---|
| `find_customer_by_phone` | Contact, Lead or Deal by phone | Which one is "the customer"? Several can share a number. |
| `get_customer_summary` (open cases, upcoming appointments) | Open CRM Tasks; scheduled CRM Field Visits | No "case" record. |
| `get_order_or_case` ("where is my order?") | Deal status? | No orders. A deal stage is not a delivery status. |
| `create_case`, `add_case_note` | CRM Task or FCRM Note on a Lead or Deal | No customer-service case type. |
| `list_slots`, `book_appointment` | CRM Field Visit (a rep visits a customer) | No bookable slots or calendar of availability. |
| `log_call` | **CRM Call Log**, linked to the Contact, Lead or Deal | Close match. Needs the idempotency key: the call id can go in the Call Log `id` field, which should be checked for an existing record first. |

## Decisions needed before any code
1. **Which caller is this agent for?** Reckon's own customers phoning in, or Reckon's tenants' leads and deals being followed up by calls (outbound)? The first needs cases, orders and appointments that Reckon CRM does not have. The second fits Leads, Deals, Tasks, Call Logs and Field Visits much better, but then the agent's job (and its tools and prompt) changes from customer service to sales follow-up.
2. **If customer service:** where do orders, cases and appointment slots live? (ERPNext Sales Orders and Issues, which the other Reckon apps use? A new doctype in `reckon_crm`?)
3. **Who is "the customer"** for a phone number: Contact first, then Lead, then Deal?
4. **Authentication:** an API key and secret for a dedicated integration user (Frappe token auth), its role and permissions, and the site URL for each tenant (Reckon CRM is multi-tenant: `reckon_saas_platform`).
5. **Idempotency:** Frappe has no idempotency header. Confirm that a Call Log can be looked up by `id` (the call id) before it is created.

## What can be built now without these answers
Only `log_call` and `find_customer_by_phone` are close enough to start, and both depend on answers 3 and 4. Nothing was written, so no guess is baked into the code.

## What the sync maps (built)
| Our record | Reckon CRM record |
|---|---|
| Call (log) | CRM Call Log (name = call id), summary as an FCRM Note on a Lead or Deal |
| Case | CRM Task linked to the matched Contact, Lead or Deal |
| Case note | Comment on that Task |
| Case status | Task status (New and Callback: Todo, Open and Escalated: In Progress, Closed: Done; Escalated also sets priority High) |
| Appointment, order, customer edit | not sent |

Still open for the owner: whether Reckon wants appointments as Field Visits (they need a rep and a location, which the voice agent does not have), whether unmatched callers should create a Lead, and the integration user's API key and role.
