export type DietaryFilter = 'all' | 'veg' | 'nonveg' | 'eggetarian' | 'jain'

export const dietaryFilterOptions: readonly {
  value: DietaryFilter
  label: string
}[]

export function defaultDietaryFilter(profileDiet?: string | null): DietaryFilter
export function isDietaryFilterAllowed(
  profileDiet: string | undefined,
  requestedFilter: string,
): boolean
