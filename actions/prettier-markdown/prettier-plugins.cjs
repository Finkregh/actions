#!/usr/bin/env node
// SPDX-License-Identifier: MIT
// Helpers for the prettier-markdown action.
//
// The action installs prettier and its plugins into a throwaway "toolkit"
// directory instead of the workspace, so the checked out repository is never
// modified. Prettier resolves plugins named in a config file relative to that
// file, and it does that with an ESM import (NODE_PATH is not consulted), so a
// repository config that lists bare plugin names cannot see the toolkit
// install. This script bridges the two:
//
//   discover  -> which plugins does the repository declare?
//   generate  -> write a temp config that spreads the repository config and
//                rewrites every bare plugin name into an absolute path inside
//                the toolkit directory.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

const CONFIG_CANDIDATES = [
  ".prettierrc",
  ".prettierrc.json",
  ".prettierrc.json5",
  ".prettierrc.yaml",
  ".prettierrc.yml",
  ".prettierrc.toml",
  ".prettierrc.js",
  ".prettierrc.cjs",
  ".prettierrc.mjs",
  ".prettierrc.ts",
  "prettier.config.js",
  "prettier.config.cjs",
  "prettier.config.mjs",
  "prettier.config.ts",
];

// Matches bare and scoped plugin package names, e.g. prettier-plugin-toml and
// @htnabe/prettier-plugin-hugo-post. The scope must be kept: truncating it
// yields a package name that does not exist.
const PLUGIN_RE =
  /(@[a-z0-9][a-z0-9._-]*\/)?prettier-plugin-[a-z0-9][a-z0-9._-]*/gi;

function warn(message) {
  console.error(`::warning::${message}`);
}

function parseArgs(argv) {
  const args = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const token = argv[i];
    if (token.startsWith("--")) {
      const [key, inline] = token.slice(2).split("=", 2);
      if (inline !== undefined) {
        args[key] = inline;
      } else if (argv[i + 1] !== undefined && !argv[i + 1].startsWith("--")) {
        args[key] = argv[++i];
      } else {
        args[key] = true;
      }
    } else {
      args._.push(token);
    }
  }
  return args;
}

function readJson(file) {
  return JSON.parse(fs.readFileSync(file, "utf8"));
}

function configKind(file) {
  const base = path.basename(file);
  const ext = path.extname(file).toLowerCase();
  if (base === "package.json") return "package";
  if ([".yaml", ".yml"].includes(ext)) return "yaml";
  if (ext === ".toml") return "toml";
  if (ext === ".json5") return "json5";
  if (ext === ".json" || base === ".prettierrc") return "json";
  if (ext === ".mjs") return "esm";
  return "cjs";
}

function findConfig(repo) {
  for (const candidate of CONFIG_CANDIDATES) {
    const file = path.join(repo, candidate);
    if (fs.existsSync(file)) return file;
  }
  const pkgFile = path.join(repo, "package.json");
  if (fs.existsSync(pkgFile)) {
    try {
      if (readJson(pkgFile).prettier !== undefined) return pkgFile;
    } catch {
      // unreadable package.json: not a config source
    }
  }
  return "";
}

function packagePluginNames(repo) {
  const pkgFile = path.join(repo, "package.json");
  if (!fs.existsSync(pkgFile)) return [];
  try {
    const pkg = readJson(pkgFile);
    const deps = {
      ...(pkg.dependencies || {}),
      ...(pkg.devDependencies || {}),
    };
    return Object.keys(deps).filter((name) => pluginPackageName(name) !== "");
  } catch {
    return [];
  }
}

function pluginPackageName(name) {
  if (typeof name !== "string" || !name) return "";
  const bare = name.startsWith("@") ? name.split("/").slice(1).join("/") : name;
  return bare.startsWith("prettier-plugin-") ? name : "";
}

function dedupe(names) {
  const seen = new Set();
  const out = [];
  for (const name of names) {
    if (!name) continue;
    const key = name.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(name);
  }
  return out;
}

// prettier-plugin-merge must be loaded last, otherwise the plugins it wraps are
// applied after it and the merge cascade breaks.
function mergeLast(names) {
  const merge = names.filter((name) =>
    /(^|\/)prettier-plugin-merge$/.test(name),
  );
  return [...names.filter((name) => !merge.includes(name)), ...merge];
}

function declaredPluginNames(repo, config) {
  const names = [];
  if (config) {
    const kind = configKind(config);
    if (kind === "package") {
      const prettierKey = readJson(config).prettier || {};
      names.push(
        ...(JSON.stringify(prettierKey.plugins || []).match(PLUGIN_RE) || []),
      );
    } else {
      const text = fs.readFileSync(config, "utf8");
      names.push(...(text.match(PLUGIN_RE) || []));
    }
  }
  names.push(...packagePluginNames(repo));
  return mergeLast(dedupe(names));
}

function loadToolkitModule(name, toolkit) {
  const resolved = require.resolve(name, { paths: [toolkit] });
  return require(resolved);
}

function loadBase(config, toolkit) {
  const kind = configKind(config);
  switch (kind) {
    case "package":
      return readJson(config).prettier || {};
    case "json":
      return readJson(config);
    case "json5":
      try {
        return readJson(config);
      } catch {
        return loadToolkitModule("json5", toolkit).parse(
          fs.readFileSync(config, "utf8"),
        );
      }
    case "yaml":
      return loadToolkitModule("yaml", toolkit).parse(
        fs.readFileSync(config, "utf8"),
      );
    case "toml":
      return loadToolkitModule("smol-toml", toolkit).parse(
        fs.readFileSync(config, "utf8"),
      );
    default:
      return null; // js configs are required by the generated config itself
  }
}

function resolvePlugin(entry, toolkit) {
  if (entry === null || entry === undefined) return "";
  const name = typeof entry === "string" ? entry : "";
  if (!name) return "";
  // Only real paths are passed through. `name.includes("/")` would misclassify
  // scoped packages such as @scope/prettier-plugin-x as paths.
  const looksLikePath =
    path.isAbsolute(name) || name.startsWith("./") || name.startsWith("../");
  if (looksLikePath) return name;
  try {
    return require.resolve(name, { paths: [toolkit] });
  } catch {
    warn(`prettier plugin '${name}' could not be resolved from the toolkit`);
    return name;
  }
}

function jsString(value) {
  return JSON.stringify(value);
}

function discover(args) {
  const repo = args.repo || process.cwd();
  const config = args.config === true ? "" : args.config || findConfig(repo);
  const explicit =
    args.explicit && args.explicit !== "auto" ? args.explicit : "";
  const plugins = explicit
    ? mergeLast(dedupe(explicit.split(/\s+/).filter(Boolean)))
    : declaredPluginNames(repo, config);
  process.stdout.write(
    `${JSON.stringify({ config: config || "", explicit: Boolean(explicit), plugins })}\n`,
  );
}

function generate(args) {
  const repo = args.repo || process.cwd();
  const toolkit = args.toolkit;
  const out = args.out;
  if (!toolkit || !out) {
    console.error("::error::generate needs --toolkit and --out");
    process.exit(1);
  }
  const config = args.config === true ? "" : args.config || "";
  const explicit = args.plugins && args.plugins !== "auto" ? args.plugins : "";
  const base = config ? loadBase(config, toolkit) : {};
  const basePlugins = base && Array.isArray(base.plugins) ? base.plugins : [];
  const discovered = explicit
    ? explicit.split(/\s+/).filter(Boolean)
    : [
        ...declaredPluginNames(repo, config),
        ...basePlugins.map((entry) => String(entry)),
      ];
  const plugins = mergeLast(
    dedupe(discovered.map((entry) => resolvePlugin(entry, toolkit))),
  ).filter(Boolean);

  const esm = configKind(config) === "esm" || out.endsWith(".mjs");
  const pluginList = `[${plugins.map(jsString).join(", ")}]`;
  let text;
  if (esm) {
    let baseExpr = "{}";
    if (config) {
      baseExpr = base
        ? JSON.stringify(base, null, 2)
        : `(await import(${jsString(path.resolve(config))})).default`;
    }
    text = [
      "// generated by the prettier-markdown action; not part of the repository",
      'import { createRequire } from "node:module";',
      "const require = createRequire(import.meta.url);",
      `const base = ${baseExpr};`,
      `export default { ...base, plugins: ${pluginList} };`,
      "",
    ].join("\n");
  } else {
    let baseExpr = "{}";
    if (config) {
      baseExpr = base
        ? JSON.stringify(base, null, 2)
        : `require(${jsString(path.resolve(config))})`;
    }
    text = [
      "// generated by the prettier-markdown action; not part of the repository",
      `const base = ${baseExpr};`,
      `module.exports = { ...base, plugins: ${pluginList} };`,
      "",
    ].join("\n");
  }
  fs.mkdirSync(path.dirname(path.resolve(out)), { recursive: true });
  fs.writeFileSync(out, text);
  process.stdout.write(
    `${JSON.stringify({ config: config || "", plugins, out })}\n`,
  );
}

const args = parseArgs(process.argv.slice(2));
const command = args._[0];
switch (command) {
  case "discover":
    discover(args);
    break;
  case "generate":
    generate(args);
    break;
  default:
    console.error(
      `::error::unknown command '${command}' (expected discover or generate)`,
    );
    process.exit(1);
}
