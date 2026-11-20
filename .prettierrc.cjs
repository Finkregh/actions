// Prettier plugins for this repository.
//
// The prettier-markdown action infers the plugin set from this file when the
// `prettier_plugins` input is left at its "auto" default, so the list lives in
// exactly one place. Locally the plugins must be installed next to this file
// (`npm install prettier prettier-plugin-toml prettier-plugin-sh
// prettier-plugin-merge`); in CI the action installs them into a temp toolkit
// directory.
//
// prettier-plugin-merge must stay last: it has to wrap the other plugins.
module.exports = {
  plugins: [
    "prettier-plugin-toml",
    "prettier-plugin-sh",
    "prettier-plugin-merge",
  ],
};
