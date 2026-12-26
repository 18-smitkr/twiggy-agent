export const dietaryFilterOptions = [
  { value: 'all', label: 'All compatible dishes' },
  { value: 'veg', label: 'Vegetarian' },
  { value: 'nonveg', label: 'Non-vegetarian' },
  { value: 'eggetarian', label: 'Eggetarian' },
  { value: 'jain', label: 'Jain-friendly' },
]

const allowedByProfile = {
  veg: new Set(['all', 'veg', 'jain']),
  jain: new Set(['all', 'jain']),
  eggetarian: new Set(['all', 'veg', 'eggetarian', 'jain']),
  nonveg: new Set(['all', 'veg', 'nonveg', 'eggetarian', 'jain']),
}

export function defaultDietaryFilter(profileDiet) {
  return Object.hasOwn(allowedByProfile, profileDiet) ? profileDiet : 'all'
}

export function isDietaryFilterAllowed(profileDiet, requestedFilter) {
  return allowedByProfile[profileDiet]?.has(requestedFilter) ?? requestedFilter === 'all'
}
