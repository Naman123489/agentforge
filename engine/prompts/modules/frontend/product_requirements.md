Product requirements:
- Call EVERY contract operation from the UI (the checks verify this). If a resource has both PUT and PATCH,
  use both (e.g. PUT when saving the edit form, PATCH for a quick toggle or rename).
- Sessions: the login token is OPAQUE (not a JWT). Never decode, split or validate it in the browser. The user is
  signed in when getToken() returns a token, including right after a page reload; the client clears it on a 401.
- Every data view has loading, empty and error states; every form validates input, shows the server's error
  message, disables its submit while pending, and confirms success. Handle 401 by asking the user to log in.
- Responsive (works at 360px wide and on desktop), keyboard accessible, labelled inputs, visible focus.
- A coherent visual design that fits THIS product (see Design below).
- No placeholders: no TODO, lorem ipsum, href="#", empty click handlers, alert(), fake data or fake charts.

