export type FrameCandidate = {
  frameSeq: number
  frameId: string
  imageUrl: string
  displayUrl?: string
  overlays: unknown[]
  width: number
  height: number
  source: string
}

type Pending = {
  candidate: FrameCandidate
  controller: AbortController
  loaded: boolean
  displayUrl?: string
}

function revokeIfBlob(url: string | undefined) {
  if (url && url.startsWith('blob:') && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
    URL.revokeObjectURL(url)
  }
}

/** A newer sequence is the only key allowed to replace an in-flight frame. */
export class AtomicFrameBuffer {
  private pending: Pending | undefined
  private committedSeq = -1
  private committedBlobUrl: string | undefined
  private disposed = false

  constructor(
    private readonly commit: (candidate: FrameCandidate) => void,
    private readonly onError?: (error: unknown, candidate: FrameCandidate) => void,
  ) {}

  submit(candidate: FrameCandidate, decode: (url: string, signal: AbortSignal) => Promise<string | void>) {
    if (this.disposed || !candidate.frameId || !candidate.imageUrl || candidate.frameSeq < this.committedSeq) return
    const pending = this.pending
    if (pending && candidate.frameSeq < pending.candidate.frameSeq) return
    if (pending && candidate.frameSeq === pending.candidate.frameSeq && candidate.frameId !== pending.candidate.frameId) return
    if (pending && candidate.frameSeq === pending.candidate.frameSeq && candidate.frameId === pending.candidate.frameId) {
      if (candidate.imageUrl !== pending.candidate.imageUrl) {
        pending.controller.abort()
        this.start(candidate, decode)
        return
      }
      pending.candidate = { ...candidate, displayUrl: pending.displayUrl ?? candidate.displayUrl }
      if (pending.loaded && candidate.frameSeq >= this.committedSeq) this.commitCandidate(pending)
      return
    }
    pending?.controller.abort()
    this.start(candidate, decode)
  }

  private start(candidate: FrameCandidate, decode: (url: string, signal: AbortSignal) => Promise<string | void>) {
    const next: Pending = { candidate, controller: new AbortController(), loaded: false }
    this.pending = next
    void decode(candidate.imageUrl, next.controller.signal).then((resolvedUrl) => {
      const displayUrl = typeof resolvedUrl === 'string' && resolvedUrl ? resolvedUrl : candidate.imageUrl
      if (this.disposed || next.controller.signal.aborted || this.pending !== next) {
        if (displayUrl !== this.committedBlobUrl) revokeIfBlob(displayUrl)
        return
      }
      next.loaded = true
      next.displayUrl = displayUrl
      next.candidate = { ...next.candidate, displayUrl }
      this.commitCandidate(next)
    }).catch((error: unknown) => {
      if (this.disposed || next.controller.signal.aborted || this.pending !== next) return
      this.onError?.(error, next.candidate)
    })
  }

  dispose() {
    this.disposed = true
    this.pending?.controller.abort()
    this.pending = undefined
    revokeIfBlob(this.committedBlobUrl)
    this.committedBlobUrl = undefined
  }

  private commitCandidate(pending: Pending) {
    if (pending.candidate.frameSeq < this.committedSeq) return
    this.committedSeq = pending.candidate.frameSeq
    const nextUrl = pending.displayUrl ?? pending.candidate.displayUrl
    if (this.committedBlobUrl && this.committedBlobUrl !== nextUrl) {
      revokeIfBlob(this.committedBlobUrl)
    }
    this.committedBlobUrl = nextUrl && nextUrl.startsWith('blob:') ? nextUrl : undefined
    this.commit({ ...pending.candidate, displayUrl: nextUrl ?? pending.candidate.imageUrl })
  }
}
