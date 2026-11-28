import { provideHttpClient, withFetch, withInterceptors } from '@angular/common/http';
import { type ApplicationConfig, provideBrowserGlobalErrorListeners } from '@angular/core';
import { provideRouter, withComponentInputBinding } from '@angular/router';
import { provideZard } from '@/shared/core/provider/providezard';
import { routes } from './app.routes';
import { authInterceptor } from './core/auth/auth';
import { connectionInterceptor } from './core/net/connection';

export const appConfig: ApplicationConfig = {
  providers: [
    provideBrowserGlobalErrorListeners(),
    provideRouter(routes, withComponentInputBinding()),
    provideHttpClient(withFetch(), withInterceptors([authInterceptor, connectionInterceptor])),
    provideZard(),
  ],
};
