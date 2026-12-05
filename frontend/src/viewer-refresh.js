// Viewer refresh reads synchronized data only; it never starts a sync job.
export function createViewerRefresh({ loadInventory, loadMappings }) {
  let pending = null;
  return () => {
    if (!pending) pending = Promise.allSettled([loadInventory(), loadMappings()]).finally(() => { pending = null; });
    return pending;
  };
}
