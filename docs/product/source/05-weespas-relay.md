# Weespas Mobility — Weespas Relay: multi-carrier parcel delivery

> **Owner reference document** (discussion reference, 16 December 2026), supplied by the Project Owner on
> 2026-12-17. Status as stated: **agreed product direction and architectural decision** for future specification
> and implementation within Weespas Mobility. Planned at: [`../roadmap-m13-m23.md#m22`](../roadmap-m13-m23.md#m22).

> **Dated note, 2026-12-19.** The Owner re-supplied this document with the instruction to include what is not yet
> implemented from M13 onwards. Compared with this record it is unchanged; the step sequence R1 – R8 and the
> completing criteria AC-22-12 … 16 are in [`../implementation-plan-m13-m23.md#m22-r`](../implementation-plan-m13-m23.md#m22-r).

## 1. Vision
Relay is an additional **delivery type within the existing Weespas Mobility service**: a parcel travels from sender
to recipient through multiple authorised transport providers, each responsible for one section of the journey. It
formalises what already happens informally in Kenya, adding structured carrier matching, coordinated exchange
points, verified handovers, continuous journey visibility and clear responsibility.
**One parcel, one delivery order, one continuous journey — potentially multiple carriers and delivery legs.**

## 2. Architectural decision (AGREED)
Relay is a **delivery type alongside the existing delivery options — not a separate marketplace, application or
platform**. It reuses: business and user identity; driver and carrier records; permissions and verification; vehicle
and location information; delivery orders; dispatch and delivery workflows; notifications and communication;
financial records and settlement; tracking and audit; Mobile, Desktop and Web interfaces. It adds its own
multi-carrier workflow while staying integrated with Mobility.

## 3. Problem
Finding one carrier for a whole journey can be hard (e.g. Mirimaini → Langata NHC Houses via Juja and Nairobi CBD).
Informal coordination means missed connections, waiting, parcels arriving before the next carrier, recipients
missing the vehicle, unclear responsibility for loss/damage, limited visibility and payment coordination problems.

## 4. Core model
| Concept | Meaning |
|---|---|
| Parcel | The physical item |
| Delivery order | The complete request, sender → recipient |
| Journey | The whole route from original pickup to final delivery |
| Journey leg | One section assigned to a particular carrier |
| Carrier | The authorised person/organisation responsible for a leg |
| Exchange point | A designated place where custody transfers |
| Handover | The recorded transfer of responsibility between carriers |

One delivery order may contain several legs (Leg 1 Mirimaini → Juja; Leg 2 Juja → CBD; Leg 3 CBD → Langata). The
buyer sees one order and one journey. Each leg has its own carrier, origin, destination, expected arrival, status
and custody record; completing a leg advances the parcel to the next stage of the same order.

## 5. Carrier participation
Independent riders; existing Mobility drivers; registered courier businesses; fleet businesses; suitable bus and
transport operators; other authorised partners. A registered carrier may invite another, but **an invitation never
authorises carrying parcels**: onboarding, identity, business, vehicle and regulatory checks come first. Licensed
operators connect through a business/integration arrangement. **Registration with Weespas ≠ legal authorisation to
provide a transport or courier service.**

## 6. Carrier matching
Per leg: current/declared route; pickup and destination; proximity to the exchange point; destination
compatibility; operating areas; capacity; vehicle suitability; existing assignments; expected arrival;
availability; verified reliability; price and terms; required authorisations. Not merely the closest carrier. Each
leg is matched independently while the whole journey is evaluated for feasible connections.

## 7. Exchange points and coordinated handovers
An exchange point is an appropriate transport facility, business location, authorised partner location or another
agreed safe, accessible place. Coordination: identification of outgoing and receiving carriers; agreed location;
expected arrival window for both; arrival and delay notifications; parcel identification; verification of both
carriers; parcel condition and seal integrity; recorded acknowledgement from both; custody transfer in the record.
**Geographic proximity alone is never a handover.** Parcels are never left unattended at roadsides, bus stops or
unauthorised places; a holding facility is an authorised exchange location with a defined custody process.

## 8. Chain of custody
Each handover records: delivery order and parcel reference; outgoing carrier; incoming carrier; exchange point;
timestamp; location; condition; seal/package verification; confirmation by the outgoing carrier; confirmation by
the receiving carrier; any exception. Mechanism: a unique parcel QR code + one-time handover code + confirmation by
both carriers. **The outgoing carrier remains responsible until the receiving carrier's confirmation is recorded.**
A holding facility's operator has a defined custody responsibility.

## 9. Missed connections and exceptions
Scheduled handovers (location + window); arrival coordination; **waiting limits**; delay detection and response;
secure holding at an authorised facility; reassignment of the next leg; rescheduling; return or alternative
delivery. Buyers and carriers get understandable status. **A parcel never becomes unaccounted for because one
connection failed.**

## 10. Continuous tracking
One journey view: original pickup; planned legs; current responsible carrier; current stage; completed legs; next
exchange point; expected handover time; handover confirmation; delays and exceptions; estimated final delivery;
final confirmation. Mobility's privacy and permission rules apply: the buyer sees parcel progress, not carriers'
unrelated movements or other customers' details.

## 11. Pricing and finance
Transparent price for the whole journey; reconcilable: total to the buyer; cost per leg; amount per carrier;
exchange-point/handling charges; approved platform charge; buyer-approved adjustments; cancellation and refund
rules; failed-connection costs; return and reassignment charges; settlement status per carrier. The buyer never
negotiates with or pays each carrier separately. Carrier compensation, contractual liability, insurance and dispute
arrangements are formally defined before live operation.

## 12. Final delivery
The final carrier completes delivery; recorded: arrival; recipient/authorised receiver verification; proof of
delivery (one-time code, QR, other authorised evidence); time; condition; exceptions/disputes. The order closes only
on confirmed final delivery or a recorded authorised exception.

## 13. Privacy, security, regulation
Only authorised carriers see their assigned legs; exact customer information only when necessary; exchange-point
information only to relevant participants; buyers see their own journey; carrier access limited to scope; handover
records protected from unauthorised modification; tracking has access and retention controls; invitations and
onboarding never bypass verification. Establish whether Relay operates through licensed courier partners, a
courier-hailing arrangement or another authorised model; bus and other operators are not assumed authorised for
every commercial parcel. Communications Authority courier licensing, insurance, liability, safety and
data-protection requirements are established before commercial launch.

## 14. Frontend experiences (never backend-only)
| User | Experience |
|---|---|
| Buyer | Select Relay; see progress, exchange points, updates |
| Shop / Seller | Create a Relay delivery request; monitor the journey |
| Carrier | See eligible legs; accept; navigate to exchange points; confirm custody transfers |
| Fleet Manager | Manage vehicles and drivers participating in Relay |
| Exchange-point operator | Receive, hold, identify and release parcels through controlled handover workflows |
| Weespas Administrator | Monitor operations; investigate exceptions; audit custody; manage controls |

Clear states for every parcel and leg; no carrier needs to exchange personal telephone numbers to establish custody
or find the next step.

## 15. Principles
Relay stays a delivery type within Mobility · reuses identity, business, permissions, order, tracking,
notification, financial foundations · one delivery order throughout · multiple carriers and independently managed
legs · reliable exchange-point and handover process · auditable chain of custody · coordinated arrivals and missed
connections · one buyer-facing tracking experience · reconciled leg and carrier finance · exposed through the right
interfaces · future carrier/fleet integrations through controlled interfaces · no separate Relay marketplace.
The complete journey is verified: creation → matching → pickup → each handover → final delivery → reconciliation.

## 16. Success measures (targets set from pilots and real operating data — not invented in advance)
End-to-end completion rate; handover success rate; missed-connection rate; transfer waiting time; on-time delivery;
carrier matching time; carrier utilisation; chain-of-custody completeness; loss and damage rate; reassignment rate;
cost per completed parcel; buyer satisfaction; dispute resolution time; financial reconciliation rate.

## 17. Scope boundary
In scope: Relay as an additional delivery type within Mobility. **Not in scope:** a separate Relay marketplace or
application; a general-purpose transport marketplace outside Mobility; pastoralist and rangeland intelligence;
wider industry and livelihood capability packages; other unrelated verticals (possible future opportunities).

## 18. Guiding principle
*One parcel, one delivery order, multiple authorised carriers where necessary, verified handovers, continuous
tracking and accountable delivery from sender to recipient.*
