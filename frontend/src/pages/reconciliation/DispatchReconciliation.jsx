import ReconciliationWorkbench from './ReconciliationWorkbench'

/** Dispatch reconciliation — out-turn and dispatch evidence for a location. */
function DispatchReconciliation({ locations, loggedInUser }) {
  return (
    <ReconciliationWorkbench
      stage="DISPATCH"
      title="Dispatch Reconciliation"
      description="Compare captured dispatch (out-turn, vessel and metered) quantities with the signed-off (effective) position for a location, product and measure."
      locations={locations}
      loggedInUser={loggedInUser}
    />
  )
}

export default DispatchReconciliation
