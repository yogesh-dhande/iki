/** jsdom loads no stylesheets and says nothing about them. React holds back a viewer until its
 * own have loaded, so report each one loaded as soon as it's added, as a browser would. */
if (typeof document !== "undefined")
  new MutationObserver((changes) => {
    for (const { addedNodes } of changes)
      for (const node of addedNodes)
        if (node instanceof HTMLLinkElement && /^(stylesheet|preload)$/.test(node.rel))
          node.dispatchEvent(new Event("load"));
  }).observe(document, { childList: true, subtree: true });
