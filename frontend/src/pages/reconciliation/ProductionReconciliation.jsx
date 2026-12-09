import ReconciliationWorkbench from './ReconciliationWorkbench'

/** Production reconciliation — tank gauging and flowmeter evidence for a location. */
function ProductionReconciliation({ locations, loggedInUser }) {
  return (
    <ReconciliationWorkbench
      stage="PRODUCTION"
      title="Production Reconciliation"
      description="Compare captured tank-gauging and flowmeter production with the signed-off (effective) position for a location, product and measure."
      locations={locations}
      loggedInUser={loggedInUser}
    />
  )
}

export default ProductionReconciliation
