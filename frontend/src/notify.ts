// Telling the user something needs them when they are not looking at the page: a desktop notification where the browser
// allows it, and the tab's title either way. Nothing here can fail the page: a browser without notifications is left alone

function allowed() {
  return typeof Notification !== 'undefined' && Notification.permission === 'granted';
}

// Asks once for permission to notify. Browsers only allow the question after the user has done something, so it is asked as they send a message
export function askToNotify() {
  try {
    if (typeof Notification !== 'undefined' && Notification.permission === 'default') void Notification.requestPermission();
  } catch {
    // an old browser, or one that refuses: the tab title still says a card is waiting
  }
}

// A desktop notification, shown only when the page is in the background. Returns whether one was shown
export function announce(title: string, body: string): boolean {
  if (!allowed() || !document.hidden) return false;

  try {
    const shown = new Notification(title, { body, tag: 'approval' });

    shown.onclick = () => {
      window.focus();
      shown.close();
    };

    return true;
  } catch {
    return false;
  }
}

// Puts a message in front of the tab's title while it is given, and takes it away again. Returns the function that undoes it
export function titleWhile(message: string | null): () => void {
  if (!message) return () => {};

  const before = document.title;

  document.title = `${message} · ${before}`;

  return () => {
    document.title = before;
  };
}
