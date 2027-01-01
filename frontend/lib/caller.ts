// Simulated caller ID: what a real phone line would tell the clinic about who is
// calling. Kept in page state only and sent when a line opens. The server checks
// it again.

export type CallerId = { first_name: string; last_name: string; phone: string };

export const DEFAULT_CALLER: CallerId = { first_name: "Jordan", last_name: "Lee", phone: "212 555 0199" };

const MAX_LENGTH = 60;
// Letters, spaces, hyphens, apostrophes and periods.
const NAME = /^[\p{L} .'\u2019-]+$/u;

function validName(value: string): boolean {
  const name = value.trim();
  return name.length > 0 && name.length <= MAX_LENGTH && NAME.test(name);
}

function validPhone(value: string): boolean {
  return value.length <= MAX_LENGTH && /^(\+?1)?\d{10}$/.test(value.replace(/[\s().-]/g, ""));
}

/** What to tell the user, or null when the caller ID can be sent. */
export function callerError(caller: CallerId): string | null {
  if (!validName(caller.first_name)) return "Enter a first name using letters only.";
  if (!validName(caller.last_name)) return "Enter a last name using letters only.";
  if (!validPhone(caller.phone)) return "Enter a 10-digit US phone number.";
  return null;
}
