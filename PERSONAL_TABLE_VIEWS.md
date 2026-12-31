# Personal table views

**My view** is available in Tank Operation Summary, Out-Turn Summary and Operation Transaction Register. Each signed-in user has one saved view per page. It follows the account across browsers.

1. Select **My view** in the toolbar.
2. Find a column by name. Use the checkboxes to choose what appears. To keep only a few columns, use **Clear all**, then select at least one.
3. Use **First**, **↑** and **↓** to arrange columns. Clear the search box to see the full order.
4. Choose a visible column under **Sort rows by** and select ascending or descending order. Choosing **Default order** restores the page's standard row order.
5. Select **Save view**. **Cancel** discards unsaved changes. **Reset to default** immediately restores this page's defaults for your account.

The register keeps selection and ticket actions available. The summaries retain their existing date window and row limits. A custom sort ranks matching records before the result is limited. Narrow the date range when a report indicates additional records. Previous stock, receipt and dispatch are calculated chronologically regardless of display order.

Summary exports and the register's **Export selected** use visible columns. **Export full CSV** uses the register's standard export format and active filters. Filters and selected tickets are separate from saved views.

## Administration

Users with the existing view permission can save personal settings. In Out-Turn Summary, **Shared defaults** remains available to users with **Edit Out-Turn Summary**. It controls the default configuration for everyone. Use **My view** for individual changes.

Deploy the backend and frontend together. Backend startup creates the `personal_table_views` table with a composite key of user ID and module. The server derives ownership from the authenticated session and checks the page permission on save and reset. Page responses include `personal_view`. The endpoint `PUT /me/table-views/{module}` accepts ordered column keys, hidden keys, a sort key and direction. Sending an empty object resets the view.

Common summary sorts use ticket metadata before constructing page rows. Sorting by derived movement values requires calculating those values across the matching date window. Register field-count sorting likewise requires counts across matching tickets. Default requests retain the existing page-level optimizations.
