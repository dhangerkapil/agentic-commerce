/*
 * The fixed sentences the page sends for the traveller. The server's consent gate reads
 * the words of a reply, so each control sends one exact sentence. They live here so the
 * page and its checks — `console.check.ts`, and the Python tests that read this file —
 * agree.
 */

/** The answer that approves a pending booking. */
export const CONFIRM_BOOKING = 'Yes, confirm the booking.'
/** The answer that declines it. */
export const DECLINE_BOOKING = 'Not yet — hold off on booking.'
/** *Book this trip*: prepare a booking to approve later. */
export const REQUEST_BOOKING = 'Please book this trip'
/**
 * *Prepare again* on an expired approval. Asks for a new booking hold and nothing else:
 * the Shopping equivalent, "check out now", sent while an old hold was still on screen,
 * was taken as an attempt to confirm that hold. This names the preparation step and has no
 * word of approval in it, so it can only produce a new hold to approve in a later message.
 */
export const PREPARE_BOOKING = 'Please prepare a new booking for this trip so I can review it.'
