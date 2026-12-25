// Step script for the first-run product tour. Each step pins a real page
// (App.tsx's hash route), the demo-paper lifecycle stage that page should be
// showing, and a CSS selector for the element the Spotlight dims around —
// see Spotlight.tsx for how these get rendered and OnboardingContext.tsx for
// how stepping through them drives navigation and demoStage.
import type { FlaggedPaper } from "../types";

export type TourRoute = "new" | "saved" | "lab-context";
export type DemoStage = "hidden" | "flagged" | "saved";

export interface TourStep {
  id: string;
  route: TourRoute;
  target: string;
  demoStage: DemoStage;
  title: string;
  description: string;
}

export const DEMO_PAPER_ID = "__onboarding_demo__";

// A fake, deliberately goofy FlaggedPaper rendered only while the tour is on
// the step(s) that need it — never sent to or fetched from the backend, and
// obviously made up so nobody mistakes it for a real result. Removed the
// instant the tour advances past it (see OnboardingContext's demoStage).
export const DEMO_PAPER: FlaggedPaper = {
  id: DEMO_PAPER_ID,
  title: "Do Squirrels Peer-Review Each Other's Acorn Caches?",
  abstract:
    "A tongue-in-cheek example abstract — baskr shows the real thing here for papers it actually flags.",
  authors: ["A. Nutkins", "B. Bushytail"],
  source: "arxiv",
  doi: null,
  published_at: new Date().toISOString(),
  pdf_url: null,
  url: null,
  matched_context: [
    {
      id: "__onboarding_demo_ctx__",
      type: "question",
      text: "Do squirrels use social validation before burying acorns?",
      score: 0.82,
    },
  ],
  label: "EXTENDS",
  reason:
    "Example: baskr matched this (entirely made-up) paper to your open question and explains the connection right here — a real flag comes with a real explanation just like this one.",
  keyword: "acorn peer review",
  top_similarity: 0.82,
  breakthrough_potential: null,
  flagged_at: new Date().toISOString(),
  reviewed: false,
  saved_at: null,
};

export const TOUR_STEPS: TourStep[] = [
  {
    id: "nav-review",
    route: "new",
    target: '[data-tour="nav-review"]',
    demoStage: "hidden",
    title: "Research review",
    description:
      "This is Research review — baskr's main feed. It fills up automatically as new papers get screened against your lab's context.",
  },
  {
    id: "papers-heading",
    route: "new",
    target: '[data-tour="papers-heading"]',
    demoStage: "hidden",
    title: "Flagged publications",
    description:
      "Every paper baskr flags for your lab shows up here, newest first — with the reasoning behind each flag.",
  },
  {
    id: "demo-paper",
    route: "new",
    target: '[data-tour="demo-paper"]',
    demoStage: "flagged",
    title: "An example flag",
    description:
      "Here's an example. baskr just flagged this paper as a possible extension of your research, with a short explanation of why it matched.",
  },
  {
    id: "papers-filter",
    route: "new",
    target: '[data-tour="papers-filter"]',
    demoStage: "flagged",
    title: "Filter the feed",
    description:
      "Use this to narrow the feed to one kind of flag — proposed answers, contradictions, extensions, or background reading.",
  },
  {
    id: "nav-saved",
    route: "saved",
    target: '[data-tour="nav-saved"]',
    demoStage: "saved",
    title: "Saved papers",
    description:
      "We just saved that example paper for you. This tab is where anything you save from Research review ends up, so you can find it again later.",
  },
  {
    id: "saved-heading",
    route: "saved",
    target: '[data-tour="saved-heading"]',
    demoStage: "saved",
    title: "Your saved papers",
    description:
      "Every paper you save lands here, newest first, ready whenever you want to come back to it.",
  },
  {
    id: "demo-paper-saved",
    route: "saved",
    target: '[data-tour="demo-paper-saved"]',
    demoStage: "saved",
    title: "A saved paper",
    description:
      "Saved papers keep their flag and the reasoning that came with it, plus the context they matched.",
  },
  {
    id: "saved-sort",
    route: "saved",
    target: '[data-tour="saved-sort"]',
    demoStage: "saved",
    title: "Sort your saved papers",
    description:
      "Sort saved papers by publish date, title, or relevance to your context.",
  },
  {
    id: "saved-view",
    route: "saved",
    target: '[data-tour="saved-view"]',
    demoStage: "saved",
    title: "Switch views",
    description:
      "Switch to a condensed table once you've saved enough papers that the detailed view gets long.",
  },
  {
    id: "nav-lab-context",
    route: "lab-context",
    target: '[data-tour="nav-lab-context"]',
    demoStage: "hidden",
    title: "Lab context",
    description:
      "Last stop: Lab context. This is where you tell baskr what your lab actually cares about, so it knows what to flag.",
  },
  {
    id: "context-import",
    route: "lab-context",
    target: '[data-tour="context-import"]',
    demoStage: "hidden",
    title: "Import from a PDF",
    description:
      "This is how baskr learns what your lab cares about. Upload a paper, grant, or protocol PDF and baskr pulls out candidate context for you to review before saving. Try it now, or skip ahead — you can always come back to it.",
  },
  {
    id: "context-add",
    route: "lab-context",
    target: '[data-tour="context-add"]',
    demoStage: "hidden",
    title: "Add context by hand",
    description:
      "Or add context yourself: an open question, an assumption, a finding, or a method — anything that should guide what gets flagged.",
  },
  {
    id: "context-filter",
    route: "lab-context",
    target: '[data-tour="context-filter"]',
    demoStage: "hidden",
    title: "Filter your context",
    description:
      "As your context list grows, filter it by type to find what you're looking for.",
  },
  {
    id: "context-list",
    route: "lab-context",
    target: '[data-tour="context-list"]',
    demoStage: "hidden",
    title: "Your research context",
    description:
      "Everything you add here — by hand or from a PDF — feeds baskr's screening. The more context you add, the sharper your flagged feed gets. That's the tour — you're ready to go.",
  },
];
