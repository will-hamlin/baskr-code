import InstanceLinks from "../InstanceLinks";
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import "./landing.css";
import {
  CLIENT_GUIDE_URL,
  CLIENT_INSTALLER_DOC_URL,
  CONNECT_GUIDE_URL,
  CONNECT_HASH,
  CONTRIBUTING_URL,
  INSTALL_DOC_URL,
  LICENSE_URL,
  REPO_URL,
  SECURITY_URL,
  SERVER_GUIDE_URL,
  SERVER_INSTALLER_DOC_URL,
  SIGN_IN_HASH,
} from "./links";

type Label = "Answers" | "Extends" | "Contradicts";

interface ExampleFlag {
  label: Label;
  title: string;
  source: string;
  reason: string;
  context: string;
}

// Illustrative only: these papers are invented to show what a flag looks like.
const EXAMPLE: ExampleFlag[] = [
  {
    label: "Answers",
    title:
      "Gut-derived propionate crosses the blood-brain barrier and restores microglial phagocytosis in aged mice",
    source: "bioRxiv",
    reason:
      "Reports a direct mechanism by which a microbial metabolite alters microglial function, which is the open question in your context.",
    context:
      "How do short-chain fatty acids from the gut change microglial behaviour in the ageing brain?",
  },
  {
    label: "Extends",
    title:
      "A single-nucleus atlas of microglial states across 14 mouse brain regions",
    source: "PubMed",
    reason:
      "Adds region-resolved microglial states to the cortical dataset your work relies on. Method and markers are reusable.",
    context:
      "We profile microglial activation states in cortex with single-nucleus RNA-seq.",
  },
  {
    label: "Contradicts",
    title:
      "Germ-free mice show no deficit in microglial maturation under controlled diet",
    source: "medRxiv",
    reason:
      "Finds normal maturation without a microbiome once diet is controlled, against the assumption stated in your context.",
    context:
      "Assumption: a complex microbiome is required for normal microglial maturation.",
  },
];

const POINTS = [
  ["Open source", "AGPL-3.0"],
  ["Server–client", "Run one server, connect anywhere"],
  ["Reasoned", "Every flag says why"],
  ["Private", "Your database, your keys"],
];

const SERVER_PARTS = [
  ["PostgreSQL", "Research context, flags, and feedback"],
  ["Redis Stack", "Vector search and cached embeddings"],
  ["Embeddings", "Local Ollama, or OpenAI with your key"],
  ["Classification", "Claude, with your Anthropic key"],
];

const STEPS = [
  {
    title: "Describe your work",
    body: "From any client, write the questions you are chasing, the findings you rely on, and the assumptions you want challenged. Or upload a paper, or import a reference library.",
  },
  {
    title: "The server reads what is published",
    body: "It compares new papers from PubMed, arXiv, bioRxiv, medRxiv, and OpenAlex with your context, and a language model reads the close ones. It keeps going when no client is open.",
  },
  {
    title: "Review a short feed",
    body: "Open the desktop app or a browser. Only papers that bear on your work are there, each with a label, the reason, and the context it matched. Save what is useful. Dismiss the rest.",
  },
];

// The same wording the feed uses for each flag.
const RELATION: Record<Label, string> = {
  Answers: "Proposed answer to open question",
  Extends: "Possible extension of research",
  Contradicts: "Proposed contradiction",
};

function Relation({ label }: { label: Label }) {
  return (
    <span className="relation" data-relation={label.toUpperCase()}>
      {label.toUpperCase()} · {RELATION[label]}
    </span>
  );
}

const LABELS: [Label, string][] = [
  ["Answers", "Addresses one of your open questions."],
  ["Extends", "Builds on your direction with a new method, dataset, or result."],
  ["Contradicts", "Challenges an assumption or finding you depend on."],
];

const GET_CODE = { "Any system": `git clone ${REPO_URL}.git baskr\ncd baskr` };

const SERVER_INSTALL = {
  "macOS / Linux": "bash installers/server/install-server.sh",
  Windows: ".\\installers\\server\\install-server.cmd",
};

const CLIENT_INSTALL = {
  "Desktop (macOS / Linux)": "bash installers/client/install-client.sh",
  "Desktop (Windows)": ".\\installers\\client\\install-client.cmd",
  "Web client (local)": "bash installers/client/install-web-client.sh",
};

const GUIDES = [
  {
    title: "Server installer guide",
    href: SERVER_GUIDE_URL,
    body: "Five-step Setup Wizard, Docker stack, and HTTPS proxy.",
  },
  {
    title: "Client installer guide",
    href: CLIENT_GUIDE_URL,
    body: "Windows, macOS, and Linux desktop app, plus local web client.",
  },
  {
    title: "Connecting server and client",
    href: CONNECT_GUIDE_URL,
    body: "baskr://connect links, invites, token security, and troubleshooting.",
  },
];

const QUESTIONS = [
  {
    q: "How is this different from a PubMed or Scholar alert?",
    a: "An alert matches keywords. baskr compares each paper with what you wrote about your own work and tells you whether it answers, extends, or contradicts it, and why. It only watches, and never answers questions about the literature.",
  },
  {
    q: "Do I need both a server and a client?",
    a: "Someone runs the server, and everyone reads from a client. One server is enough for a whole lab: each person gets a separate workspace and connects from the desktop app or a browser. On your own, run both on the same computer.",
  },
  {
    q: "How are access tokens kept safe?",
    a: "The desktop app encrypts tokens with your system keychain and ties each one to the server that issued it, so it is never sent to another. Without a keychain, it forgets them when it closes. Browsers keep a separate sign-in for each server. New people join by invite only.",
  },
  {
    q: "Where does my research context go?",
    a: "It is stored in the database of the server you connect to. That server sends it to Anthropic to compare papers with it, and to OpenAI if the operator chose OpenAI embeddings. With local Ollama, embeddings stay on the server.",
  },
  {
    q: "Which sources does it watch?",
    a: "PubMed, arXiv, bioRxiv, medRxiv, and OpenAlex. You choose the categories and search terms that cover your field.",
  },
  {
    q: "Can I leave?",
    a: "Yes. Export your workspace as a ZIP, and your saved papers as CSL-JSON or Markdown. The code is open, so you can move to a server of your own.",
  },
];

function InstallBlock({ name, commands }: { name: string; commands: Record<string, string> }) {
  const id = useId();
  const options = Object.keys(commands);
  const [selected, setSelected] = useState(options[0]);
  const [copied, setCopied] = useState(false);
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
  const command = commands[selected];

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const select = (option: string) => {
    setSelected(option);
    setCopied(false);
  };

  const move = (event: KeyboardEvent) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const next = (options.indexOf(selected) + step + options.length) % options.length;
    select(options[next]);
    tabs.current[next]?.focus();
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="lp-install" role="group" aria-label={`${name} install commands`}>
      <div className="lp-tabs">
        <div role="tablist" aria-label={`${name} platform`} onKeyDown={move}>
          {options.map((option, index) => (
            <button
              key={option}
              ref={(node) => { tabs.current[index] = node; }}
              type="button"
              role="tab"
              id={`${id}-tab-${index}`}
              aria-selected={selected === option}
              aria-controls={`${id}-panel`}
              tabIndex={selected === option ? 0 : -1}
              className="lp-tab"
              onClick={() => select(option)}
            >
              {option}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="lp-copy"
          aria-label={`${copied ? "Copied" : "Copy"} ${name.toLowerCase()} commands`}
          onClick={copy}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre
        className="lp-code"
        role="tabpanel"
        id={`${id}-panel`}
        aria-labelledby={`${id}-tab-${options.indexOf(selected)}`}
        tabIndex={0}
      >
        <code>{command}</code>
      </pre>
    </div>
  );
}

/** An arrow between two parts of the diagram. It turns to point down where the
 * parts stack. The labels say what travels, so the drawing itself is hidden. */
function Flow({ both = false, children }: { both?: boolean; children: ReactNode }) {
  return (
    <div className="lp-flow">
      <svg viewBox="0 0 56 12" aria-hidden="true" focusable="false">
        <path d={both ? "M7 1 1 6l6 5M1 6h54M49 1l6 5-6 5" : "M1 6h54M49 1l6 5-6 5"} />
      </svg>
      <p>{children}</p>
    </div>
  );
}

function ArchitectureDiagram() {
  return (
    <figure className="lp-diagram">
      <div className="lp-diagram-row">
        <div className="lp-node">
          <h3>Academic sources</h3>
          <p>PubMed, arXiv, bioRxiv, medRxiv, and OpenAlex</p>
        </div>
        <Flow>New papers</Flow>
        <div className="lp-node lp-node-server">
          <h3>baskr Server</h3>
          <p>Runs in Docker on your computer, a lab machine, or a VPS</p>
          <dl>
            {SERVER_PARTS.map(([part, role]) => (
              <div key={part}>
                <dt>{part}</dt>
                <dd>{role}</dd>
              </div>
            ))}
          </dl>
        </div>
        <Flow both>Your context and your feed</Flow>
        <div className="lp-node">
          <h3>baskr Clients</h3>
          <dl>
            <div>
              <dt>Desktop app</dt>
              <dd>Windows, macOS, and Linux. Tokens are encrypted with the OS keychain.</dd>
            </div>
            <div>
              <dt>Browser web client</dt>
              <dd>Nothing to install.</dd>
            </div>
          </dl>
          <p className="lp-node-foot">
            A <code>baskr://connect</code> link opens the app with the server filled in.
          </p>
        </div>
      </div>
      <figcaption>
        The server fetches each paper once for everyone on it. Each workspace
        sees only its own context and feed.
      </figcaption>
    </figure>
  );
}

export default function Landing() {
  useEffect(() => {
    const previous = document.title;
    document.title = "baskr. New papers, read against your questions";
    return () => {
      document.title = previous;
    };
  }, []);
  // The page appears after the sign-in check, so the browser has already looked
  // for the section in the address and found nothing.
  useEffect(() => {
    document.getElementById(window.location.hash.slice(1))?.scrollIntoView();
  }, []);

  return (
    <div className="lp">
      <div className="lp-masthead">
        <header className="lp-nav">
          <a className="lp-brand" href="#/" aria-label="baskr home">
            <img src="/shark-logo-white.png" alt="" />
            <span>baskr</span>
          </a>
          <nav aria-label="Site">
            <a href="#architecture">Architecture</a>
            <a href="#how">How it works</a>
            <a href="#self-host">Install</a>
            <a href={REPO_URL}>GitHub</a>
            <a href={SIGN_IN_HASH}>Sign in</a>
          </nav>
        </header>
      </div>

      <main>
        <section className="lp-hero">
          <h1>New papers, read against your questions.</h1>
          <p className="lp-tagline">
            baskr is an open-source server–client literature monitor. Run a
            baskr Server for yourself or your lab, and connect from the desktop
            app or any web browser. When a paper answers, extends, or
            contradicts your work, it tells you why.
          </p>
          <div className="lp-actions">
            <a className="lp-button lp-primary" href={CONNECT_HASH}>
              Connect to a server
            </a>
            <a className="lp-button" href="#self-host">
              Install server &amp; client
            </a>
            <a className="lp-link" href={REPO_URL}>
              Read the source
            </a>
          </div>
        </section>

        <section className="lp-example" aria-labelledby="lp-example-title">
          <div className="lp-section-head">
            <p className="lp-eyebrow" id="lp-example-title">
              Example feed
            </p>
            <p className="lp-note">Illustrative papers, not real results.</p>
          </div>
          <ol className="lp-feed">
            {EXAMPLE.map((flag) => (
              <li key={flag.title} className="lp-flag">
                <div>
                  <Relation label={flag.label} />
                  <h3>{flag.title}</h3>
                  <p className="lp-flag-source">{flag.source}</p>
                  <p className="lp-flag-reason">{flag.reason}</p>
                </div>
                <p className="lp-matched">
                  <span>Matched your context</span>
                  <q>{flag.context}</q>
                </p>
              </li>
            ))}
          </ol>
        </section>

        <ul className="lp-points">
          {POINTS.map(([name, detail]) => (
            <li key={name}>
              <span className="lp-eyebrow">{name}</span>
              <span>{detail}</span>
            </li>
          ))}
        </ul>

        <section className="lp-section" id="architecture" aria-labelledby="lp-architecture">
          <h2 id="lp-architecture">One server, any client.</h2>
          <p className="lp-lede">
            The server does the reading and keeps your data. Clients are how
            you look at it, from as many devices as you like.
          </p>
          <ArchitectureDiagram />
        </section>

        <section className="lp-section" id="how" aria-labelledby="lp-how">
          <h2 id="lp-how">It only watches.</h2>
          <ol className="lp-steps">
            {STEPS.map((step, index) => (
              <li key={step.title}>
                <span className="lp-eyebrow">
                  {String(index + 1).padStart(2, "0")}
                </span>
                <h3>{step.title}</h3>
                <p>{step.body}</p>
              </li>
            ))}
          </ol>
        </section>

        <section className="lp-section" aria-labelledby="lp-labels">
          <h2 id="lp-labels">Three reasons to interrupt you.</h2>
          <dl className="lp-labels">
            {LABELS.map(([name, meaning]) => (
              <div key={name}>
                <dt>
                  <Relation label={name} />
                </dt>
                <dd>{meaning}</dd>
              </div>
            ))}
          </dl>
          <p className="lp-aside">
            Everything else is background, and stays out of your feed.
          </p>
        </section>

        <section className="lp-section" id="self-host" aria-labelledby="lp-host">
          {/* A second address for this section, for links that say "install". */}
          <span id="install" />
          <h2 id="lp-host">Install the server, then connect your client.</h2>

          <div className="lp-install-step">
            <h3>Get the code</h3>
            <p>
              Do this once on each computer, for the server, a client, or both.
              Run the commands below in the new folder.
            </p>
            <InstallBlock name="Download" commands={GET_CODE} />
          </div>

          <div className="lp-install-step">
            <h3>Step 1. Install a baskr Server</h3>
            <p>
              You need Docker, Python 3.11 or newer, and an Anthropic API key.
              Skip this step if your lab already runs a server.
            </p>
            <InstallBlock name="Server" commands={SERVER_INSTALL} />
            <p>
              This opens a guided five-step Setup Wizard. It keeps PostgreSQL
              and Redis on a private Docker network, can turn on automatic HTTPS
              with Caddy on a dedicated proxy network, and finishes with a
              one-click <code>baskr://connect</code> link. On a headless VPS,
              use <code>--cli</code> or <code>--non-interactive</code>.{" "}
              <a href={SERVER_INSTALLER_DOC_URL}>All server options</a>
            </p>
          </div>

          <div className="lp-install-step">
            <h3>Step 2. Install the baskr Client</h3>
            <p>
              You need Node.js 22.12 or newer. To install nothing, open{" "}
              <a href={CONNECT_HASH}>the connect page</a> in your browser. The
              server has to allow this site's address first.
            </p>
            <InstallBlock name="Client" commands={CLIENT_INSTALL} />
            <p>
              Native installers (<code>.exe</code>, <code>.dmg</code>,{" "}
              <code>.AppImage</code>, and <code>.deb</code>) are built on GitHub
              for every release tag. On Windows, the local web client starts
              with <code>install-web-client.cmd</code>.{" "}
              <a href={CLIENT_INSTALLER_DOC_URL}>All client options</a>
            </p>
          </div>

          <h3 className="lp-guides-title">Setup guides with screenshots</h3>
          <ul className="lp-guides">
            {GUIDES.map((guide) => (
              <li key={guide.href}>
                <a href={guide.href}>{guide.title}</a>
                <p>{guide.body}</p>
              </li>
            ))}
          </ul>
          <p className="lp-aside">
            <a href={INSTALL_DOC_URL}>Install guide</a>
            <span aria-hidden="true"> · </span>
            <a href={LICENSE_URL}>AGPL-3.0</a>
            <span aria-hidden="true"> · </span>
            <a href={CONTRIBUTING_URL}>Contribute</a>
          </p>
        </section>

        <section className="lp-section" aria-labelledby="lp-questions">
          <h2 id="lp-questions">Questions</h2>
          <dl className="lp-faq">
            {QUESTIONS.map(({ q, a }) => (
              <div key={q}>
                <dt>{q}</dt>
                <dd>{a}</dd>
              </div>
            ))}
          </dl>
        </section>

        <section className="lp-section lp-close" aria-labelledby="lp-close">
          <h2 id="lp-close">Stop searching for what you would have missed.</h2>
          <div className="lp-actions">
            <a className="lp-button lp-primary" href={CONNECT_HASH}>
              Connect to a server
            </a>
            <a className="lp-button" href="#self-host">
              Install server &amp; client
            </a>
          </div>
        </section>
      </main>

      <footer className="lp-footer">
        <span>baskr · AGPL-3.0</span>
        <nav aria-label="Footer">
          <a href={REPO_URL}>GitHub</a>
          <a href={INSTALL_DOC_URL}>Install</a>
          <a href={CONNECT_GUIDE_URL}>Guides</a>
          <a href={SECURITY_URL}>Security</a>
          <a href={LICENSE_URL}>Licence</a>
          <InstanceLinks />
        </nav>
      </footer>
    </div>
  );
}
