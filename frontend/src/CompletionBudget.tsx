export function completionBudgetLabel(limit: number | null) {
  return limit === null ? 'Provider-managed completion budget' : limit.toLocaleString() + ' token completion ceiling';
}

export function previewCostLabel(limit: number | null, estimate?: number | null, maximum?: number | null) {
  if (limit === null) {
    return maximum == null ? 'Potential maximum cost unavailable'
      : 'Potential maximum cost at catalog rates · USD ' + maximum.toFixed(8);
  }
  return estimate == null ? 'Estimated cost unavailable' : 'Estimated cost at standard rates · USD ' + estimate.toFixed(8);
}
