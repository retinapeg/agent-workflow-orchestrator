/* The comparison Leo reads after trying the three. Kept short: a few words a cell. */
(function () {
  AWO.compareRows = [
    { label: "At the centre", cells: {
      thread: "The conversation.",
      stage: "The agents.",
      bench: "The code." } },
    { label: "Everyday coding", cells: {
      thread: "Where it is most at home. Ask, read, reply.",
      stage: "Works, but a whole stage is more than one question needs.",
      bench: "Strong when the question is about code you can point at." } },
    { label: "A team at work", cells: {
      thread: "The team joins the conversation. A dock carries the live state so the talk stays readable.",
      stage: "Its best moment. Everyone is visible at once and you can walk up to any of them.",
      bench: "Competing takes side by side on the real code. Who is doing what comes second." } },
    { label: "Overnight", cells: {
      thread: "A night becomes a log and a morning message. Easy to read, slower to scan 14 jobs.",
      stage: "A team of teams reads at a glance. Go into the one that is in trouble.",
      bench: "Becomes a review of finished changes, one at a time. Best for deciding what to keep." } },
    { label: "Choosing models and effort", cells: {
      thread: "Tokens in a sentence.",
      stage: "Drop a model on an agent. Click its ring.",
      bench: "A small menu on each step." } },
    { label: "Stepping in", cells: {
      thread: "Reply to one agent and see it was read.",
      stage: "Select an agent and speak to it.",
      bench: "Comment on the very line." } },
    { label: "To learn", cells: {
      thread: "Nothing, if you have used a chat app.",
      stage: "A minute. Panning and zooming are part of it.",
      bench: "Familiar if you read changes. More on screen at once." } },
    { label: "To build", cells: {
      thread: "Least. One column and a handful of cards.",
      stage: "Most. A surface that pans, zooms, drags and lays itself out.",
      bench: "In between. A very good code view and its margin." } },
  ];
  AWO.compareNote =
    "<b>These are previews. Nothing here runs a model.</b> The engine underneath already does the core of the story: " +
    "a plan by a chosen model, several takes at once in separate copies of the project, tests that decide, review by the other family, " +
    "a limit on rounds, Stop, unattended runs in a queue, and keeping a result. " +
    "<b>It cannot yet do six things every direction shows:</b> carry on a conversation with the same agent (each request starts fresh today); " +
    "tell a working agent something, or pause it (only Stop exists); set effort for one agent or mid-run (it is one setting for a whole run); " +
    "put a pair inside a take; have a lead split one coding job into teams that work in parallel (today a queue runs jobs one after another); " +
    "and stop to ask you before touching a protected file (today it simply may not touch it). Whichever direction you choose, that engine work comes with it.";
})();
