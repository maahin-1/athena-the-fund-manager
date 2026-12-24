/** The help page text. It is `docs/help.md` word for word (the compliance review's section 6.4): the server does not serve that file, so the page carries the same text and a Python test
 * (tests/test_help_text.py) keeps the two equal. One JSON string per line, so the test can read them without running this file. */
export const HELP_LINES = [
  "# Using Athena safely",
  "",
  "**What Athena is.** Open-source research software for Indian stocks, run on your own computer. It is not advice, not a research report, and not a SEBI-registered service. The people who wrote it are not registered advisers or research analysts.",
  "",
  "**What the ratings mean.** Buy, Sell, Hold and Review come from written rules applied to what several language models said about figures computed in code. Conviction is cut down because the models have not beaten simple baselines in our tests. Treat a rating as a starting point for your own reading.",
  "",
  "**What leaves your computer.**",
  "- To your model provider (OpenRouter, NVIDIA, OpenAI, or a coding agent you pick): the figures, filing passages and headlines used for an analysis; your chat messages; and, only if you turn on broker tools, your funds, holdings and orders. Free tiers may keep or train on what you send. OpenRouter lets you turn that off in its privacy settings. NVIDIA's free catalogue is meant for evaluation.",
  "- To your broker: logins and orders, from your own account.",
  "- To public websites (NSE, news sites, Wikipedia, SEBI, RBI): ordinary requests for public pages and files. NSE's terms restrict automated collection; you are responsible for how you use it.",
  "- Nothing is sent to the Athena authors. There is no telemetry.",
  "",
  "**Coding agents as models.** If you pick Claude Code, Athena runs your own installed copy under your own account and that vendor's terms. Codex, Gemini CLI and other coding tools are not used as models: Athena runs a coding agent only when it can confirm that the agent's own tools (files, shell, network) are switched off. Some vendors do not allow subscription sign-ins to be used by other software; use an API key where the vendor asks for one. Using a subscription this way may breach the vendor's terms and can get your account limited.",
  "",
  "**Real orders.** Paper is the default. Real orders need a limits file you write, a static IP registered with your broker (required since 1 April 2026), and a confirmation you type at a console. Athena sends delivery limit orders only, one at a time. Do not run it for other people's accounts.",
  "",
  "**Keys.** Stored in `.athena/keys.json` on this computer, shown back only as \"set\" or \"not set\", and sent only to their own provider. Delete them from the settings panel.",
  "",
  "**Adding a key and what each setting does.** Open the chat column and press Settings.",
  "- **Keys.** Paste a provider key (OpenRouter, NVIDIA or OpenAI) into its field and press Save. The field is emptied and the key is shown back only as \"set\". Delete forgets it.",
  "- **Providers.** Switch a provider on or off, and use the arrows to set the order Athena tries them in.",
  "- **Coding agent.** Tick the warning box to switch one on or to check it. Check sends one prompt on your own subscription or account and uses some of its allowance.",
  "- **Judge.** Asks for a judge from another model family than the analysts, when one is set up.",
  "- **Broker tools.** Off by default. When on, the chat can read your funds, holdings and orders, and they go to the model provider you chose. For that, OpenRouter's free models and NVIDIA's free catalogue are left out unless you also allow free models.",
  "",
  "**Which model answers, and Connections.** The chat column shows which model is answering and lets you connect more. Open the chat column and press Connections.",
  "- **The badge.** The row under the chat title names the model that answered your last message, or the one that will answer the next (\"next: ...\"): its model line (Claude, GPT, Gemini, Llama, Nemotron, Mistral, Qwen, DeepSeek and so on), the company that made it (its family), and whether it came through an API key or a coding agent. A green dot means a model, or the direct path for simple questions, can answer; a grey dot means no model is set up. Pressing the badge opens Connections.",
  "- **What each state means.** Connected: switched on and usable now, with the models you can use listed. Switched off: a key is set but the provider is off. Needs a key: add one, or Connect. Ready to switch on, or installed: sign in, then press Check, are the steps of a coding agent. A row that says not detected means Athena did not find that program on this computer: install it, then sign in. A row that says not supported cannot be used by Athena, and it says why.",
  "- **OpenRouter.** Connect opens OpenRouter's own sign-in page in a new tab, where you can sign in with a Google (Gmail) account. Athena keeps only the key OpenRouter returns, shown as \"set\", and does not switch it on or put it first until you say so. OpenAI and NVIDIA take a pasted API key.",
  "- **Claude Code.** Sign in opens Claude Code's own sign-in in its own window. You type there; Athena never reads what you type or the login Claude Code keeps. The row turns to connected only after Check passes, which sends one prompt on your own subscription.",
  "- **Not supported.** Codex cannot be run with its tools switched off, and Gemini CLI's lock-down has not been checked yet, so Athena does not use them as models, and Antigravity is an editor, not a command-line agent Athena can run. You can use Athena from Antigravity by adding Athena's MCP server, if your version supports MCP servers (docs/agents.md).",
  "- **Subscriptions cannot be connected.** A ChatGPT, Gemini or Google One subscription cannot be connected: those vendors offer no sign-in for other apps, so Athena cannot sign into one, and a Gmail sign-in connects OpenRouter only. To use OpenAI's models, add an OpenAI API key.",
  "",
  "**Choosing models.** Athena picks the models itself, in the provider order set in Settings. To choose them, open the chat column, press Settings and use Models for the analysis.",
  "- **Roles.** Analysts, Judge and Chat each have a menu. Automatic keeps the provider order. A role with a pick asks that model first; the other roles are unchanged. While \"Judge from another family\" is on, a judge of the same family as the analysts is refused and cannot be saved; a judge whose family is not known never counts as the same family.",
  "- **The lists.** Each menu shows a short fixed list of models, grouped by company and by how Athena reaches them (OpenRouter, NVIDIA, OpenAI, Claude Code or one of your other APIs), for the connections that work now. The list is written into Athena and is not fetched, so a newer model can be missing: choose Other model id and type it. Athena checks only the shape of a typed id, not whether the vendor has that model.",
  "- **If a model fails.** Analysts and Judge have a box, \"fall back if it fails\", ticked by default. Ticked, Athena carries on with the models that role uses otherwise; unticked, the role fails instead of using a model you did not pick. Settings notes a pick that a provider refused, as it may have been removed.",
  "- **Models used.** After an analysis, a line starting \"Models:\" under the verdict, in the Verdict panel and in the chat's analysis result, says which model answered for each role. When another model answered than the one asked, the line says \"asked X, answered Y (fallback)\". A verdict made before this existed has no such line.",
  "- **Other APIs.** In Connections, Other APIs (OpenAI-compatible) adds up to 4 connections to another vendor's API or a model server on this computer: a name, a label, a base URL, 1 to 8 model ids and an optional key. A base URL starts with https://, or with http:// only for 127.0.0.1 or localhost. An address on a private network is refused, and a redirect is not followed. The key is shown back only as \"set\" or \"not set\" and is sent only to that connection's address. A connection is used only when you pick one of its models.",
  "- **Broker data and other APIs.** With broker tools on, a connection at 127.0.0.1 or localhost can be used for the chat and then sees your funds, holdings and orders. A connection anywhere else never gets them: it is not used for that turn.",
  "- **Other coding tools.** Codex, opencode and other command-line tools cannot be added: Athena cannot check that their own tools are switched off, so nothing accepts a program or its flags. Use that vendor's API as an other API, or use Athena from that tool through its MCP server (docs/agents.md).",
  "",
  "**Quick answers and the portfolio guide.** Simple questions are answered fast, and the Portfolio helps you connect a broker.",
  "- **Simple answers.** A plain price question, such as \"price of Bajaj Auto\", is answered from the last stored daily close with no model call, and says so: last stored daily close, not a live price. Anything with more in it, such as \"and should I buy\", goes to the model as usual. Untick \"Answer simple questions without a model\" in Settings, under Chat, to send every question to the model (the setting is stored as `always_use_model`).",
  "- **Stored close or live price.** A stored close is the last end-of-day price in this computer's data, with its date. A live price comes from the dashboard's own stream while the market is open, and the Quote and Portfolio panels label it live. The chat does not quote a live price.",
  "- **The portfolio guide.** When no broker is connected, the Broker tab of the Portfolio shows a guide instead of an empty page: each broker, the names of the settings it needs and whether each is set or not set (never the value), and the steps. Copy check command copies a command for you to run in a terminal opened in the Athena folder. Refresh reads the portfolio again, and Open Connections goes to the broker section there. The page never logs in, never writes your broker settings and never sends an order. The Paper tab works with or without a broker.",
  "",
  "**Background data jobs.** The Jobs panel (add it from the panel list) shows each data job: its switch, the hours it waits after a good run, how its last run went, when the next one is and the last error. A job runs only while something runs the jobs: the dashboard when it was started with its jobs, or the optional schedule. These jobs use the network, and some call a model.",
  "- **Switch and gap.** Click on or off to switch a job, or type the hours (0.25 to 744) and press Enter. The supervisor reads the change at its next step; a run that is going is not stopped.",
  "- **Run now.** Starts the job at once in the background, also when it is switched off (it asks first). It is refused, naming what holds the lock, while the job or something it needs is running. If the answer is lost the panel says the job may have started: look at the table before trying again.",
  "- **Schedule.** Off unless you ask. `athena jobs schedule on` registers a task of your operating system that runs the due jobs at 08:00 and 20:30 while the dashboard is closed, and `athena jobs schedule off` removes it.",
];

export const HELP_TEXT = HELP_LINES.join('\n');

const INLINE = /(\*\*[^*]+\*\*|`[^`]+`)/;

/** One line of text with **bold** and `code` made into elements. Every piece of text goes in with `textContent`: nothing here parses markup. */
export function renderInline(doc: Document, text: string): Node[] {
  return text
    .split(INLINE)
    .filter((part) => part !== '')
    .map((part) => {
      const mark = part.startsWith('**') && part.endsWith('**') && part.length > 4 ? 'strong' : part.startsWith('`') && part.endsWith('`') && part.length > 2 ? 'code' : null;
      if (!mark) return doc.createTextNode(part);
      const e = doc.createElement(mark);
      e.textContent = part.slice(mark === 'strong' ? 2 : 1, mark === 'strong' ? -2 : -1);
      return e;
    });
}

/** The small markdown the help page and the first-run screen use: a `# ` heading, paragraphs, `- ` lists and bold. Built with `textContent`, never `innerHTML`. */
export function renderHelp(text: string, doc: Document = document): HTMLElement {
  const root = doc.createElement('div');
  root.className = 'help-text';
  let paragraph: string[] = [];
  let list: HTMLUListElement | null = null;
  const flush = (): void => {
    if (paragraph.length > 0) {
      const p = doc.createElement('p');
      p.append(...renderInline(doc, paragraph.join(' ')));
      root.append(p);
    }
    paragraph = [];
  };
  for (const line of text.split('\n')) {
    if (line.trim() === '') {
      flush();
      list = null;
    } else if (line.startsWith('# ')) {
      flush();
      list = null;
      const h = doc.createElement('h2');
      h.textContent = line.slice(2);
      root.append(h);
    } else if (line.startsWith('- ')) {
      flush();
      if (!list) {
        list = doc.createElement('ul');
        root.append(list);
      }
      const li = doc.createElement('li');
      li.append(...renderInline(doc, line.slice(2)));
      list.append(li);
    } else {
      list = null;
      paragraph.push(line);
    }
  }
  flush();
  return root;
}
