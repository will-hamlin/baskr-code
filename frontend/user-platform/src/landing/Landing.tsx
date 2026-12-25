import InstanceLinks from "../InstanceLinks";
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import "./landing.css";
import {
  CLIENT_GUIDE_URL,
  CONNECT_GUIDE_URL,
  CONNECT_HASH,
  INSTALL_DOC_URL,
  LICENSE_URL,
  REPO_URL,
  SECURITY_URL,
  SERVER_GUIDE_URL,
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
    title: "Gut-derived propionate restores microglial phagocytosis in aged mice",
    source: "bioRxiv",
    reason: "Shows how a microbial metabolite changes microglial function, which is your open question.",
    context: "How do short-chain fatty acids from the gut change microglia in the ageing brain?",
  },
  {
    label: "Extends",
    title: "A single-nucleus atlas of microglial states across 14 mouse brain regions",
    source: "PubMed",
    reason: "Adds 13 regions to the cortical data your work relies on.",
    context: "We profile microglial activation in cortex with single-nucleus RNA-seq.",
  },
  {
    label: "Contradicts",
    title: "Germ-free mice show normal microglial maturation under controlled diet",
    source: "medRxiv",
    reason: "Finds normal maturation without a microbiome, against your assumption.",
    context: "A complex microbiome is required for normal microglial maturation.",
  },
];

const STEPS = [
  {
    title: "You describe your work",
    body: "Write down your questions, findings, and assumptions. You can also upload a paper or import a reference library.",
  },
  {
    title: "Your server reads new papers",
    body: "It compares each one with your notes. Claude then reads the close matches and decides how they relate to your work.",
  },
  {
    title: "You review a short feed",
    body: "Each paper comes with a reason and the note it matched. Save the useful ones and dismiss the rest.",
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

const GET_CODE = { "Any system": `git clone ${REPO_URL}.git baskr\ncd baskr` };

const SERVER_INSTALL = {
  "macOS / Linux": "bash installers/server/install-server.sh",
  Windows: ".\\installers\\server\\install-server.cmd",
};

const CLIENT_INSTALL = {
  "macOS / Linux": "bash installers/client/install-client.sh",
  Windows: ".\\installers\\client\\install-client.cmd",
};

const QUESTIONS = [
  {
    q: "How is this different from a journal alert?",
    a: "An alert matches keywords. baskr compares each paper with what you wrote about your own work, and says why it matters.",
  },
  {
    q: "What does it cost?",
    a: "baskr is free. You pay Anthropic for the papers Claude reads, through your own API key.",
  },
  {
    q: "Where do my notes go?",
    a: "They are stored on your server. It sends them to Anthropic to judge papers, and to OpenAI only if you choose OpenAI embeddings.",
  },
  {
    q: "Is it finished?",
    a: "Version 0.2.0 is an early version. There are no ready-made downloads yet, so the commands above build it on your computer.",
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
          <h3>Paper sources</h3>
          <p>PubMed, arXiv, bioRxiv, medRxiv, and OpenAlex</p>
        </div>
        <Flow>New papers</Flow>
        <div className="lp-node lp-node-server">
          <h3>Your baskr Server</h3>
          <p>
            Runs in Docker on your computer, a lab machine, or a rented server.
            It does the reading and stores your notes and feed.
          </p>
        </div>
        <Flow both>Notes and feed</Flow>
        <div className="lp-node">
          <h3>Your clients</h3>
          <p>The desktop app for Windows, macOS, and Linux, or a web browser</p>
        </div>
      </div>
      <figcaption>
        One server is enough for a whole lab. Everyone gets a separate workspace.
      </figcaption>
    </figure>
  );
}

function SetupStep({ title, children, guide, command }: {
  title: string;
  children: ReactNode;
  guide?: { href: string; name: string };
  command?: ReactNode;
}) {
  return (
    <li>
      <div>
        <h3>{title}</h3>
        <p>{children}</p>
        {guide && <p><a href={guide.href}>{guide.name}</a></p>}
      </div>
      {command}
    </li>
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
            <a href="#how">How it works</a>
            <a href="#self-host">Set up</a>
            <a href={REPO_URL}>GitHub</a>
            <a href={SIGN_IN_HASH}>Sign in</a>
          </nav>
        </header>
      </div>

      <main>
        <section className="lp-hero">
          <h1>New papers, read against your questions.</h1>
          <p className="lp-tagline">
            baskr is an open-source literature monitor that you run yourself.
            It checks new papers against your own notes, and tells you which
            ones matter to your work and why.
          </p>
          <div className="lp-actions">
            <a className="lp-button lp-primary" href={REPO_URL}>
              Get baskr on GitHub
            </a>
            <a className="lp-button" href="#self-host">
              See how to set it up
            </a>
            <a className="lp-link" href={CONNECT_HASH}>
              Connect to a server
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

        <section className="lp-section" id="how" aria-labelledby="lp-how">
          <h2 id="lp-how">How it works</h2>
          <ol className="lp-steps">
            {STEPS.map((step, index) => (
              <li key={step.title}>
                <span className="lp-eyebrow">{index + 1}</span>
                <h3>{step.title}</h3>
                <p>{step.body}</p>
              </li>
            ))}
          </ol>
          <ArchitectureDiagram />
        </section>

        <section className="lp-section" id="self-host" aria-labelledby="lp-host">
          {/* A second address for this section, for links that say "install". */}
          <span id="install" />
          <h2 id="lp-host">Set it up</h2>
          <ol className="lp-setup">
            <SetupStep
              title="1. Get the code"
              command={<InstallBlock name="Download" commands={GET_CODE} />}
            >
              Or download it from <a href={REPO_URL}>GitHub</a>. Run the next
              commands in the new folder.
            </SetupStep>
            <SetupStep
              title="2. Install the server"
              guide={{ href: SERVER_GUIDE_URL, name: "Server guide with screenshots" }}
              command={<InstallBlock name="Server" commands={SERVER_INSTALL} />}
            >
              A setup wizard opens in your browser. You need Docker, Python 3.11
              or newer, and an Anthropic API key. Skip this step if your lab
              already has a server.
            </SetupStep>
            <SetupStep
              title="3. Install the desktop app"
              guide={{ href: CLIENT_GUIDE_URL, name: "Client guide with screenshots" }}
              command={<InstallBlock name="Client" commands={CLIENT_INSTALL} />}
            >
              You need Node.js 22.12 or newer. The guide also covers using a web
              browser instead.
            </SetupStep>
            <SetupStep
              title="4. Connect"
              guide={{ href: CONNECT_GUIDE_URL, name: "Connection guide with screenshots" }}
            >
              Open the <code>baskr://connect</code> link that the wizard gives
              you, name your workspace, and save your access token.
            </SetupStep>
          </ol>
        </section>

        <section className="lp-section lp-last" aria-labelledby="lp-questions">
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
      </main>

      <footer className="lp-footer">
        <span>baskr · AGPL-3.0</span>
        <nav aria-label="Footer">
          <a href={REPO_URL}>GitHub</a>
          <a href={INSTALL_DOC_URL}>Install reference</a>
          <a href={SECURITY_URL}>Security</a>
          <a href={LICENSE_URL}>Licence</a>
          <InstanceLinks />
        </nav>
      </footer>
    </div>
  );
}
