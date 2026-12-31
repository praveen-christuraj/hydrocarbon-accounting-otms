# Historical ticket corrections

## Access

Deploy the frontend and backend together. At backend startup, the existing permission catalog sync registers the two new permissions under **Operation Transaction Register**. No new database tables or columns are required.

Both users need **View Operation Transaction** and access to the ticket's origin. Assign **Request Historical Ticket Correction** to requesters and **Review Historical Ticket Correction** to reviewers. The existing Admin and Super Admin roles retain their permission override. Even administrators cannot decide their own requests.

## Request a correction

1. Open the approved ticket from **Operation Transaction Register**. The standard workflow remains available for 24 hours from the latest approval. For older records without approval history, the system uses the ticket update time, then its creation time.
2. After the deadline, choose **Request Historical Correction**. If the ticket stayed open across the deadline, refresh it first.
3. Choose the correction type and suggested action. Include the original values, proposed values, units, source document reference and justification.
4. Select **Send for review**. Check **Correction / Revoke Requests** on the ticket for the request number and decision.

## Review a request

1. In **Operation Transaction Register**, choose **Historical reviews**. This queue excludes your own requests. Historical requests do not appear in the standard revoke task queue.
2. Open the ticket. Check the request against the saved values and supporting records.
3. Enter review remarks. Choose **Reject request** to return it for a fresh request, or **Approve for accounting checks** to record authorization.

| Status | Effect |
| --- | --- |
| Historical Pending | Awaits an independent decision. Duplicate requests are blocked. |
| Historical Rejected | The reason stays in the ticket history. An authorized user can submit a new request. |
| Historical Approved | Authorization is recorded. The ticket stays locked until the accounting safeguards are implemented. |

Stage 2 leaves ticket values, approvals, movements, reports and stock balances unchanged. It creates no ledger hold or revocation task. Approval does not schedule an automatic update. Stage 3 will need to revalidate each authorization and account for downstream effects before any edit can take effect.
