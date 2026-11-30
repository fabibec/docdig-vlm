import { HttpClient, type HttpEvent, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import type { Observable } from 'rxjs';

import type {
  ArtifactState,
  BatchOut,
  BatchUpdate,
  DocDetail,
  DocOut,
  DocUpdate,
  FlagChangeOut,
  FlagCreate,
  FlagOut,
  PageMetaUpdate,
  PageRows,
  PageUpdate,
  Paginated,
  ResolveOut,
  ReviewQueue,
  RowUpdate,
} from './api.types';

const API = '/api';

/** Thin typed wrapper around the backend. Components use httpResource() with the URL helpers. */
@Injectable({ providedIn: 'root' })
export class Api {
  private http = inject(HttpClient);

  // ---- URLs (for httpResource / <img>) ----
  batchesUrl = (page: number, size: number) => `${API}/batches?page=${page}&size=${size}`;
  batchDocsUrl = (slug: string, page: number, size: number) =>
    `${API}/batches/${slug}/docs?page=${page}&size=${size}`;
  docUrl = (slug: string) => `${API}/docs/${slug}`;
  flagsUrl = (slug: string) => `${API}/docs/${slug}/flags?open=true`;
  allFlagsUrl = (slug: string) => `${API}/docs/${slug}/flags`;
  rowsUrl = (slug: string, page: number) => `${API}/docs/${slug}/page/${page}/rows`;
  artifactUrl = (slug: string, state: ArtifactState, page: number) =>
    `${API}/docs/${slug}/artifacts/${state}/page/${page}`;
  docFileUrl = (slug: string) => `${API}/docs/${slug}/file`;

  reviewUrl(scope: { batch?: string; doc?: string }): string {
    let params = new HttpParams();
    if (scope.doc) params = params.set('doc', scope.doc);
    else if (scope.batch) params = params.set('batch', scope.batch);
    const q = params.toString();
    return `${API}/review${q ? `?${q}` : ''}`;
  }

  // ---- calls ----
  batches(page: number, size: number) {
    return this.http.get<Paginated<BatchOut>>(this.batchesUrl(page, size));
  }
  batchDocs(slug: string, page: number, size: number) {
    return this.http.get<Paginated<DocOut>>(this.batchDocsUrl(slug, page, size));
  }
  doc(slug: string) {
    return this.http.get<DocDetail>(this.docUrl(slug));
  }
  flags(slug: string) {
    return this.http.get<FlagOut[]>(this.flagsUrl(slug));
  }
  rows(slug: string, page: number) {
    return this.http.get<PageRows>(this.rowsUrl(slug, page));
  }
  review(scope: { batch?: string; doc?: string }) {
    return this.http.get<ReviewQueue>(this.reviewUrl(scope));
  }

  resolveRow(slug: string, page: number, idx: number, body: RowUpdate) {
    return this.http.post<ResolveOut>(`${API}/docs/${slug}/page/${page}/rows/${idx}/resolve`, body);
  }

  resolvePage(slug: string, page: number, body: PageUpdate) {
    return this.http.post<ResolveOut>(`${API}/docs/${slug}/page/${page}/resolve`, body);
  }

  setPageMeta(slug: string, page: number, body: PageMetaUpdate) {
    return this.http.put<ResolveOut>(`${API}/docs/${slug}/page/${page}/meta`, body);
  }

  createFlag(slug: string, body: FlagCreate) {
    return this.http.post<FlagChangeOut>(`${API}/docs/${slug}/flags`, body);
  }

  /** Only user annotations can be deleted. */
  deleteFlag(slug: string, id: number) {
    return this.http.delete<FlagChangeOut>(`${API}/docs/${slug}/flags/${id}`);
  }

  /** Undo a resolve. */
  reopenFlags(slug: string, ids: number[]) {
    return this.http.post<FlagChangeOut>(`${API}/docs/${slug}/flags/reopen`, { ids });
  }

  deleteBatch(slug: string) {
    return this.http.delete<void>(`${API}/batches/${slug}`);
  }

  updateBatch(slug: string, body: BatchUpdate) {
    return this.http.patch<BatchOut>(`${API}/batches/${slug}`, body);
  }

  updateDoc(slug: string, body: DocUpdate) {
    return this.http.patch<DocOut>(`${API}/docs/${slug}`, body);
  }

  /** `defaults`: page metadata for every page of the batch (optional, sent only when set). */
  createBatch(
    name: string,
    files: File[],
    defaults: { ringer?: string; year?: number; first_ring_no?: string } = {},
  ): Observable<HttpEvent<BatchOut>> {
    const form = new FormData();
    form.append('name', name);
    if (defaults.ringer) form.append('ringer', defaults.ringer);
    if (defaults.year !== undefined) form.append('year', String(defaults.year));
    if (defaults.first_ring_no) form.append('first_ring_no', defaults.first_ring_no);
    for (const f of files) form.append('files', f, f.name);
    return this.http.post<BatchOut>(`${API}/batches`, form, {
      reportProgress: true,
      observe: 'events',
    });
  }
}
