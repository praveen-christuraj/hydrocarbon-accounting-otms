# Tanker Tracking

## Close a convoy

1. Open **Tanker Tracking → Open Trips** and select **View** on the convoy.
2. Check each tanker. Acknowledge its arrival under **Acknowledge**. If a receiving ticket already exists, check its status before creating another. Complete the receiving ticket and have it approved.
3. Choose **Close Convoy** once in the convoy header. Review the sender and receiver NSV in barrels, the variance and tracking status for every tanker. Check discrepancies against the underlying tickets and comparison reports.
4. Enter settlement remarks if needed. **Cancel** returns to the convoy without saving. **Confirm Close Convoy** closes all remaining acknowledgements in one transaction and returns to the list.
5. Open **Closed Trips** to verify the convoy. **View** shows the operator, closure time and remarks for each tanker.

## If closure is blocked

- Every non-cancelled tanker ticket in the convoy must be approved. Resolve correction holds and outstanding draft, rejected or submitted tickets.
- Each tanker needs one sender, an acknowledgement, one matching receiving ticket and a valid NSV comparison. A recorded zero is a valid quantity. Missing quantities cannot be compared.
- For an incorrect acknowledgement, use **Revoke Ack** before receiver entry, then acknowledge the correct receipt. Closed receipts cannot be revoked. Previous actions remain in the audit log.
- If the membership changes during review, refresh tracking and review the convoy again. A failed check leaves the other tankers unchanged.
- For older partially closed convoys, closure preserves existing closure details and applies the new decision to the remaining tankers. The original ticket and comparison requirements still apply.

## Access

| Action | Permission |
| --- | --- |
| Open tracking | View Tanker Tracking |
| Acknowledge or revoke | Acknowledge Shipment Receipt or Edit Tanker Tracking |
| Create receiving ticket | Create Receiving Ticket or Create Operation Entry |
| Close the convoy | Close Tanker Movement |

The closer needs location access to every ticket under the transaction party rules. A partial view cannot authorize partial closure.

## Integration

Deploy the frontend and backend together. The existing acknowledgement table stores closure history per tanker. No database migration is required.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/tanker-tracking` | List approved tanker comparisons grouped by convoy and tanker |
| POST | `/tanker-tracking/acknowledge` | Acknowledge a sender ticket |
| POST | `/tanker-tracking/acknowledgements/{id}/revoke` | Revoke an open acknowledgement |
| POST | `/tanker-tracking/close` | Close the complete reviewed convoy |

The close request requires `convoy_number` and a `members` array with `acknowledgement_id`, `sender_transaction_id` and `receiver_transaction_id` for each tanker. The optional `closure_remarks` applies to all newly closed receipts. Clients using only an acknowledgement ID must update before deployment. Success returns `convoy_number`, `status`, `tanker_count` and `closed_count`.

The implementation is in `frontend/src/pages/TankerTracking.jsx`, `frontend/src/api/tankerTrackingApi.js` and `backend/app/routers/tanker_tracking.py`.
