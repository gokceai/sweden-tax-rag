async function callResearch(question, locale, jurisdiction, signal) {
  const endpoint = new URL("gradio_api/call/research_in_scope", document.baseURI);
  const ticket = await fetch(endpoint, {
    method: "POST", signal, headers: {"Content-Type": "application/json"},
    body: JSON.stringify({data: [question, locale, jurisdiction]})
  });
  if (ticket.status === 503) return {status: "busy"};
  if (!ticket.ok) throw Error("Search could not start");
  const {event_id: eventId} = await ticket.json();
  const response = await fetch(endpoint.toString() + "/" + encodeURIComponent(eventId), {signal});
  if (!response.ok) throw Error("Search could not finish");
  for (const event of (await response.text()).split(/\r?\n\r?\n/)) {
    if (!/^event:\s*complete\r?\n/.test(event)) continue;
    const data = event.split(/\r?\n/).filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trimStart()).join("\n");
    const [answer] = JSON.parse(data);
    return answer;
  }
  throw Error("Search ended without a result");
}
