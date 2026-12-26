const registrationFields = new Set([
  'first_name',
  'email',
  'city',
  'username',
  'password',
  'diet',
])

function messages(value) {
  const values = Array.isArray(value) ? value : [value]
  return values.filter(item => typeof item === 'string' && item.trim()).join(' ')
}

export function registrationErrors(error) {
  const body = error?.body
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    return { fieldErrors: {}, formError: error instanceof Error ? error.message : '' }
  }

  const fieldErrors = {}
  const formMessages = []
  for (const [field, value] of Object.entries(body)) {
    const message = messages(value)
    if (!message) continue
    if (registrationFields.has(field)) fieldErrors[field] = message
    else formMessages.push(message)
  }

  return { fieldErrors, formError: formMessages.join(' ') }
}
