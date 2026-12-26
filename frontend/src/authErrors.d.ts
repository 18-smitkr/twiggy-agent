export function registrationErrors(error: unknown): {
  fieldErrors: Record<string, string>
  formError: string
}
