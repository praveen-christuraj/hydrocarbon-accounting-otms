import ReconciliationWorkbench from './ReconciliationWorkbench'

/** Stock reconciliation — opening and closing boundary observations (never summed). */
function StockReconciliation({ locations, loggedInUser }) {
  return (
    <ReconciliationWorkbench
      stage="STOCK"
      title="Stock Reconciliation"
      description="Opening and closing stock are boundary observations taken from the nearest gauging on the accounting date. They are never summed across days, a missing snapshot stays unavailable, and a real zero stays zero."
      locations={locations}
      loggedInUser={loggedInUser}
    />
  )
}

export default StockReconciliation
