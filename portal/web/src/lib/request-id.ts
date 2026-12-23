/** A new id for a request that may be sent again, as a UUID's 32 hex digits. `crypto.randomUUID`
 *  does not exist on a page opened over plain HTTP. */
export const newRequestId = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
