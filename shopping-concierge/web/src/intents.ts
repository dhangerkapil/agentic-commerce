/*
 * The fixed sentences the page sends for the shopper. The server's consent gate reads the
 * words of a reply, so each control sends one exact sentence. They live here so the page
 * and its checks — `console.check.ts`, and the Python tests that read this file — agree.
 */

/** The answer that approves a pending checkout. */
export const CONFIRM_ORDER = 'Yes, place the order.'
/** The answer that declines it. */
export const DECLINE_ORDER = 'Not yet — hold off on checking out.'
/** *Check out* on a draft cart: prepare a checkout to approve later. */
export const REQUEST_CHECKOUT = 'I would like to check out now'
/**
 * *Prepare again* on an expired approval. Asks for a new checkout and nothing else: "check
 * out now", sent while an old hold was still on screen, was taken as an attempt to confirm
 * that hold, which Decision-1 refused. This names the preparation step and has no word of
 * approval in it, so it can only produce a new hold to approve in a later message.
 */
export const PREPARE_CHECKOUT = 'Please prepare a new checkout for my cart so I can review it.'
