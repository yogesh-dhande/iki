/**
 * Help (ADR 0176): the guide to recording an experiment, in Iki's documentation. The
 * account menu opens it, on the server's pages as in the app, and so does an empty
 * notebook. Its address is navigation.json's `help`, the one place it's kept.
 */

import navigation from "../../../server/src/iki_server/web/navigation.json";

export const HELP: { label: string; href: string } = navigation.help;
