/// <reference types="vite/client" />

// Here for one expression: `import.meta.env.DEV`. The boot screen used to tell every
// customer who hit an authentication failure to start a local Python process and check
// a dev proxy, which is true advice addressed to the wrong person. That advice now
// renders only where it applies, and this is what makes the flag typed rather than
// something cast at the call site.
