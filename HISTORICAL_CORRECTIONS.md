# Historical ticket corrections

## Access

Deploy the frontend and backend together. At backend startup, the existing permission catalog sync registers the two new permissions under **Operation Transaction Register**. Backend startup creates the historical_revisions table through the existing SQLAlchemy startup process. Existing ticket and ledger columns are unchanged. Back up the database and verify table creation in staging before rollout.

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
| Historical Approved | Only the original requester can prepare an edit. The approved ticket remains live. |
| Historical Submitted | An independent reviewer can preview and decide the proposed revision. |
| Historical Applied | The ticket has been re-approved. Updated stock, affected draft reconciliation flags and audit entries are committed together. |

## Prepare and apply changes

1. The requester also needs **Edit Operation Entry**, **Review Operation Transaction** and **Submit Operation Transaction**. Reopen the authorized ticket in the register and choose **Edit historical ticket**. Verify the original measurements and the calculated quantities against the source records, especially when calibration or master data has changed.
2. Choose **Submit correction for review** and confirm. The backend simulates the edit and stock rebuild in a database savepoint, rolls it back and stores the proposal and impact separately. Reports continue using the approved ticket.
3. The reviewer opens **Historical reviews** and selects the submitted ticket. Choose **Preview accounting impact**. Check the field changes, stock changes for every listed ticket and draft reconciliations. Enter remarks. **Approve and apply changes** also requires **Review Operation Transaction** and **Approve Operation Transaction**. Normal location and workflow rules still apply.
4. Approval rechecks requester access, the original ticket, movement dependencies, reconciliations and recalculated impact. The ledger uses the effective gauging date and time. Later physical snapshots retain their measured stock while the system recalculates prior stock and movement. Recreate affected draft reconciliations before submission.
5. If checks fail, the original approval remains in effect. Retry transient failures after checking the ticket status. For stale proposals choose **Reject changes** and request a new review. Reviewers can also **Withdraw authorization** on an authorized ticket before submission. Use the request number in the audit log for decision details. Original and proposed values remain in historical_revisions after a submitted revision is decided.

## Scope and safeguards

- Supported layouts are standalone **Tank Gauging** with an active ledger and **Standard Form**. The original template, operation type, asset, locations and product are fixed. No automatic edits are made to manually entered book stock.
- Convoys, vessel stock, linked receiver tickets, trip records, tanker acknowledgements and active movement mappings require separate resolution. Historical revision does not reopen them. An affected successor with a movement link can also block a proposal.
- Missing stock, correction holds, invalid quantities, contradictory receipt or dispatch direction, submitted reconciliations and signed-off reconciliations block application. Dates between affected snapshots are included in reconciliation checks. The stock calculation uses the existing entry calculator and ledger rules. Reviewers should verify the calibration, units and calculated values before applying changes.
- The ordinary 24-hour correction process is unchanged. A historical request creates no ledger hold. Only final approval replaces approved values.
