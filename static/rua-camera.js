import { Room, RoomEvent } from "./vendor/livekit.js";

// The local server selects a watch-only RUA grant. RUA uses the publishing
// participant's identity as the camera name, including in shared rooms.
export async function connectCamera(onLost, { signal, expectedName } = {}) {
  const timeout = AbortSignal.timeout(10000);
  const response = await fetch("/api/rua-camera", {
    headers: { "X-LabAgent": "1" },
    cache: "no-store",
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || "Cannot get the RUA camera feed.");
  }
  const { name, server_url, token } = await response.json();
  signal?.throwIfAborted();
  if (!name || !server_url || !token) throw new Error("Incomplete RUA camera grant.");
  if (expectedName && expectedName !== name) {
    throw new Error("RUA camera assignment changed. Waiting for the original camera.");
  }

  const room = new Room({ adaptiveStream: false });
  let closed = false;
  let selected;
  let media;
  let timer;
  function close() {
    if (closed) return;
    closed = true;
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
    media?.removeEventListener("ended", ended);
    media?.removeEventListener("mute", muted);
    void room.disconnect().catch(() => {});
  }

  function ended() {
    lost("Video track ended.");
  }
  function muted() {
    lost("Video muted.");
  }

  let rejectWaiting;
  function abort() {
    close();
    rejectWaiting(signal.reason);
  }
  function lost(reason) {
    if (closed) return;
    close();
    const message = `RUA camera ${name}: ${reason}`;
    if (media) onLost?.(message);
    else rejectWaiting(new Error(message));
  }

  return new Promise((resolve, reject) => {
    rejectWaiting = reject;
    signal?.addEventListener("abort", abort, { once: true });
    function subscribed(track, publication, participant) {
      if (closed || media || participant.identity !== name || track.kind !== "video") return;
      if (publication !== selected) return;
      const source = track.mediaStreamTrack;
      if (publication.isMuted || source.readyState !== "live") {
        lost("The publisher is not sending video.");
        return;
      }
      media = source;
      clearTimeout(timer);
      media.addEventListener("ended", ended, { once: true });
      media.addEventListener("mute", muted, { once: true });
      resolve({ stream: new MediaStream([media]), name, close });
    }

    function select(publication, participant) {
      if (closed || selected || participant.identity !== name || publication.kind !== "video") return;
      selected = publication;
      if (publication.track) subscribed(publication.track, publication, participant);
      else publication.setSubscribed(true);
    }

    room.on(RoomEvent.TrackPublished, select);
    room.on(RoomEvent.TrackSubscribed, subscribed);
    room.on(RoomEvent.TrackUnsubscribed, (_, publication) => {
      if (publication === selected) lost("Subscription ended.");
    });
    room.on(RoomEvent.TrackUnpublished, (publication) => {
      if (publication === selected) lost("Publisher stopped the stream.");
    });
    room.on(RoomEvent.TrackSubscriptionFailed, (sid) => {
      if (sid === selected?.trackSid) lost("Subscription failed.");
    });
    room.on(RoomEvent.TrackStreamStateChanged, (publication, state) => {
      if (publication === selected && state === "paused") lost("Video paused.");
    });
    room.on(RoomEvent.TrackMuted, (publication) => {
      if (publication === selected) muted();
    });
    room.on(RoomEvent.ParticipantDisconnected, (participant) => {
      if (participant.identity === name) lost("Publisher disconnected.");
    });
    room.on(RoomEvent.Disconnected, () => lost("Room disconnected."));
    room.on(RoomEvent.Reconnecting, () => lost("Video connection interrupted."));
    timer = setTimeout(() => lost("No video received. Check the RUA room viewer."), 15000);

    room.connect(server_url, token, { autoSubscribe: false }).then(() => {
      if (closed) return;
      const participant = room.remoteParticipants.get(name);
      if (!participant) return; // A publisher joining later fires TrackPublished.
      for (const publication of participant.videoTrackPublications.values()) {
        select(publication, participant);
      }
    }).catch(() => lost("Unable to join the LiveKit room."));
  });
}

// Only a stream that was previously active may reconnect. Keep one stable
// handle so a user's Close always stops the current feed or pending retry.
export async function watchCamera({ onLost, onReconnect, onRetry, signal } = {}) {
  const controller = new AbortController();
  let active;
  let retryTimer;
  let delay = 1000;
  const handle = { stream: null, name: null, close, retry: lost };

  function close() {
    clearTimeout(retryTimer);
    signal?.removeEventListener("abort", close);
    controller.abort();
    active?.close();
    active = null;
    handle.stream = null;
  }

  function schedule(reason) {
    if (controller.signal.aborted) return;
    const wait = delay;
    delay = Math.min(delay * 2, 16000);
    retryTimer = setTimeout(async () => {
      if (controller.signal.aborted) return;
      if (document.hidden) {
        schedule(reason);
        return;
      }
      try {
        await attach();
      } catch (error) {
        schedule(error.message || "Camera still unavailable.");
        return;
      }
      if (!controller.signal.aborted && active) {
        const attached = active;
        try {
          await onReconnect?.(handle);
          if (active === attached) delay = 1000;
        } catch (error) {
          if (active !== attached) return;
          attached.close();
          await lost(error.message || "Unable to display camera video.");
        }
      }
    }, wait);
    onRetry?.(`${reason} Retrying in ${wait / 1000} s.`);
  }

  async function lost(reason) {
    if (!active || controller.signal.aborted) return;
    active.close();
    active = null;
    handle.stream = null;
    // Give the host time to tear down voice and revoke motion permissions.
    try {
      await onLost?.(reason);
    } catch {
      close();
      return;
    }
    schedule(reason);
  }

  async function attach() {
    const next = await connectCamera(lost, {
      signal: controller.signal,
      expectedName: handle.name,
    });
    controller.signal.throwIfAborted();
    active = next;
    handle.name = next.name;
    handle.stream = next.stream;
  }

  signal?.throwIfAborted();
  signal?.addEventListener("abort", close, { once: true });
  try {
    await attach();
    return handle;
  } catch (error) {
    close();
    throw error;
  }
}
