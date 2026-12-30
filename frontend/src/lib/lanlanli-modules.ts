export interface LanlanliModuleVisual {
  key: string;
  idx: string;
  serial: string;
  code: string;
  img: string;
}

export const LANLANLI_ASSETS = {
  capsuleHero: "/lanlanli/ll-capsule-hero.jpg",
  chromeSculpture: "/lanlanli/ll-chrome-sculpture.jpg",
  opticalDevice: "/lanlanli/ll-comp-device.jpg",
} as const;

export const LANLANLI_MODULES: LanlanliModuleVisual[] = [
  {
    key: "single-area-adjustment",
    idx: "MODULE 01",
    serial: "MODULE 01 / 06",
    code: "SPEC · TOPOLOGY-35",
    img: "/lanlanli/ll-comp-scanner.jpg",
  },
  {
    key: "prevsim",
    idx: "MODULE 02",
    serial: "MODULE 02 / 06",
    code: "SPEC · PRISM-3STAGE",
    img: "/lanlanli/ll-comp-prevsim.jpg",
  },
  {
    key: "ai-retouch",
    idx: "MODULE 03",
    serial: "MODULE 03 / 06",
    code: "SPEC · MACRO-BOX",
    img: "/lanlanli/ll-comp-retouch.jpg",
  },
  {
    key: "healvision",
    idx: "MODULE 04",
    serial: "MODULE 04 / 06",
    code: "SPEC · SKIN-CONSOLE",
    img: "/lanlanli/ll-comp-device.jpg",
  },
  {
    key: "second-life",
    idx: "MODULE 05",
    serial: "MODULE 05 / 06",
    code: "SPEC · PORTAL-200",
    img: "/lanlanli/ll-comp-secondlife.jpg",
  },
  {
    key: "free-image",
    idx: "MODULE 06",
    serial: "MODULE 06 / 06",
    code: "SPEC · CHROME-GEN",
    img: "/lanlanli/ll-chrome-sculpture.jpg",
  },
];

export const LANLANLI_MODULE_BY_KEY: Record<string, LanlanliModuleVisual> = {
  ...Object.fromEntries(LANLANLI_MODULES.map((m) => [m.key, m])),
  "ai-model": {
    key: "ai-model",
    idx: "CANVAS 07",
    serial: "IMAGE · 7-NODE",
    code: "SPEC · MODEL-CANVAS",
    img: "/lanlanli/ll-comp-secondlife.jpg",
  },
  "text-image-to-video": {
    key: "text-image-to-video",
    idx: "VIDEO 01",
    serial: "VIDEO · T2V / I2V",
    code: "SPEC · MOTION-GEN",
    img: "/lanlanli/ll-comp-prevsim.jpg",
  },
  "motion-mimic": {
    key: "motion-mimic",
    idx: "VIDEO 02",
    serial: "VIDEO · MIMIC",
    code: "SPEC · POSE-LOCK",
    img: "/lanlanli/ll-comp-scanner.jpg",
  },
  "micro-motion": {
    key: "micro-motion",
    idx: "VIDEO 03",
    serial: "VIDEO · MICRO",
    code: "SPEC · SUBTLE-LOOP",
    img: "/lanlanli/ll-chrome-sculpture.jpg",
  },
};

export const FEATURED_STRIP_MODULE_KEYS = [
  "single-area-adjustment",
  "prevsim",
  "ai-retouch",
  "healvision",
] as const;
