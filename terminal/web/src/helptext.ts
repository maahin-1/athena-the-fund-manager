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
  "**Coding agents as models.** If you pick Claude Code, Codex or Gemini CLI, Athena runs your own installed copy under your own account and that vendor's terms. Some vendors do not allow subscription sign-ins to be used by other software; use an API key where the vendor asks for one. Using a subscription this way may breach the vendor's terms and can get your account limited.",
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
