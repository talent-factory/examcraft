/**
 * Legal Pages Tests
 *
 * Smoke tests for Privacy, Terms and Imprint pages.
 */

import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { BrowserRouter } from 'react-router-dom';
import i18n from '../../../i18n'; // load the real i18n instance
import { PrivacyPage, TermsPage, ImprintPage } from '../';

// setupTests.ts installs a global mock for 'react-i18next' that always
// resolves keys against the German translation file, regardless of the
// requested language. The `legal.privacy.ai.functions` key is consumed via
// `t(..., { returnObjects: true })` and cast to an array in PrivacyPage.tsx
// (TF-766) — if any shipped locale's translation JSON ever lost or
// malformed that key, the resulting `.map()` call would throw at render
// time (a full-page crash for whichever language hit it, not just wrong
// copy), and the global mock cannot catch that. We unmock react-i18next
// here and drive the real i18n instance against the actual en/fr/it
// resources too (same pattern as ProfileView.test.tsx). jest.mock/unmock
// calls are hoisted above all imports by babel-plugin-jest-hoist, so this
// takes effect before the imports above (which transitively require
// 'react-i18next') are resolved.
jest.unmock('react-i18next');

const renderWithRouter = (ui: React.ReactElement) => {
  return render(<BrowserRouter>{ui}</BrowserRouter>);
};

describe('Legal pages', () => {
  // jsdom's navigator.language ('en-US') would otherwise make
  // i18next-browser-languagedetector pick 'en' instead of 'de', so force
  // the language explicitly for deterministic assertions.
  beforeAll(async () => {
    await i18n.changeLanguage('de');
  });

  it('renders the privacy policy page', () => {
    renderWithRouter(<PrivacyPage />);
    expect(screen.getByRole('heading', { name: /Datenschutzerklärung/i })).toBeInTheDocument();
    expect(screen.getByText(/Talent Factory GmbH/i)).toBeInTheDocument();
  });

  it('renders the terms of service page', () => {
    renderWithRouter(<TermsPage />);
    expect(screen.getByRole('heading', { name: /Nutzungsbedingungen/i })).toBeInTheDocument();
  });

  it('renders the imprint page', () => {
    renderWithRouter(<ImprintPage />);
    expect(screen.getByRole('heading', { name: /Impressum/i })).toBeInTheDocument();
  });

  it('renders navigation between legal pages', () => {
    renderWithRouter(<PrivacyPage />);
    expect(screen.getByRole('link', { name: /Nutzungsbedingungen/i })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Impressum/i })).toBeInTheDocument();
  });

  describe('LLM data flow section (TF-766)', () => {
    it('renders the section heading, all six function entries, and the surrounding explanatory text', () => {
      renderWithRouter(<PrivacyPage />);
      expect(
        screen.getByRole('heading', { name: /Übermittlung von Inhalten an KI-Modelle/i })
      ).toBeInTheDocument();
      expect(screen.getByText(/Human-in-the-Loop-Prinzip/i)).toBeInTheDocument();
      expect(
        screen.getByText(/nutzt KI-Modelle über ein zentrales LLM-Gateway/i)
      ).toBeInTheDocument();
      expect(screen.getByText(/Fragengenerierung:/i)).toBeInTheDocument();
      expect(screen.getByText(/Hilfe-Chat:/i)).toBeInTheDocument();
      expect(screen.getByText(/Automatische Bewertung:/i)).toBeInTheDocument();
      expect(screen.getByText(/Dokumentenindexierung:/i)).toBeInTheDocument();
      expect(screen.getByText(/Prompt-Suche \(Premium\):/i)).toBeInTheDocument();
      expect(screen.getByText(/dokumentengestützte Chat-Assistent/i)).toBeInTheDocument();
      expect(screen.getByText(/Nicht übermittelt werden:/i)).toBeInTheDocument();
      expect(screen.getByText(/Ob die Daten die EU verlassen/i)).toBeInTheDocument();
    });

    it('exposes exactly the documented AI functions as the section list, no more and no fewer', () => {
      renderWithRouter(<PrivacyPage />);
      const section = screen.getByTestId('ai-data-flows-section');
      const items = within(section).getAllByRole('listitem');
      expect(items).toHaveLength(6);
      expect(within(section).getByText(/KI-Bearbeitung und Fragencheck:/)).toBeInTheDocument();
    });

    it('anchors the section as #ai-data-flows so the footer deep link resolves to it', () => {
      renderWithRouter(<PrivacyPage />);
      const section = screen.getByTestId('ai-data-flows-section');
      expect(section).toHaveAttribute('id', 'ai-data-flows');
      expect(
        within(section).getByRole('heading', {
          name: /Übermittlung von Inhalten an KI-Modelle/i,
        })
      ).toBeInTheDocument();
    });
  });

  describe('Privacy page AI section renders safely in every shipped locale', () => {
    const AI_EDIT_LABELS: Record<string, string> = {
      de: 'KI-Bearbeitung und Fragencheck',
      en: 'AI editing and question check',
      fr: 'Édition assistée par IA et contrôle de questions',
      it: 'Modifica assistita da IA e controllo delle domande',
    };

    afterEach(async () => {
      // Reset to the suite default so a later test in this file doesn't
      // inherit a non-German locale.
      await i18n.changeLanguage('de');
    });

    it.each(['de', 'en', 'fr', 'it'])(
      'locale "%s" renders the AI section without throwing',
      async (locale) => {
        await i18n.changeLanguage(locale);
        expect(() => renderWithRouter(<PrivacyPage />)).not.toThrow();
        const section = screen.getByTestId('ai-data-flows-section');
        const items = within(section).getAllByRole('listitem');
        expect(items).toHaveLength(6);
        expect(
          within(section).getByText(
            new RegExp(`^${AI_EDIT_LABELS[locale]}:`)
          )
        ).toBeInTheDocument();
        items.forEach((item) => {
          expect(item.textContent?.trim().length).toBeGreaterThan(0);
        });
      }
    );
  });

  describe('AI editing entry lists the transmitted fields (EXAMCRAFT-383)', () => {
    afterEach(async () => {
      await i18n.changeLanguage('de');
    });

    // Must match what AI editing and the question check actually send: no topic,
    // no chat history. compliance_content.py carries the same list for Anthropic.
    it.each([
      [
        'de',
        'Fragetyp, Schwierigkeit, Fragetext, Antwortoptionen, Musterlösung und Erklärung der Frage; bei der KI-Bearbeitung zusätzlich die Sprache der Frage und die jeweilige Anweisung der Lehrperson (Schnellaktion oder Freitext) für den gewählten Textblock, nicht aber der bisherige Chatverlauf.',
        /Thema|Chat-Nachrichten/i,
      ],
      [
        'en',
        "question type, difficulty, question text, answer options, model answer and explanation of the question; for AI editing also the language of the question and the teacher's current instruction (quick action or free text) for the selected text block, but not the previous chat history.",
        /topic|chat messages/i,
      ],
      [
        'fr',
        "type de question, difficulté, énoncé, options de réponse, corrigé type et explication de la question ; pour l'édition assistée par IA, également la langue de la question et l'instruction en cours de l'enseignant (action rapide ou texte libre) pour le bloc de texte sélectionné, mais pas l'historique du chat.",
        /thème|messages du chat/i,
      ],
      [
        'it',
        'tipo di domanda, difficoltà, testo della domanda, opzioni di risposta, soluzione modello e spiegazione della domanda; per la modifica assistita da IA anche la lingua della domanda e la singola istruzione del docente (azione rapida o testo libero) per il blocco di testo selezionato, ma non la cronologia della chat.',
        /argomento|messaggi della chat/i,
      ],
    ])('locale "%s" names exactly the fields that are sent', async (locale, fields, removed) => {
      await i18n.changeLanguage(locale);
      renderWithRouter(<PrivacyPage />);
      const section = screen.getByTestId('ai-data-flows-section');
      const entry = within(section)
        .getAllByRole('listitem')
        .find((item) => item.textContent?.includes(fields));
      expect(entry).toBeDefined();
      expect(entry?.textContent).not.toMatch(removed);
    });
  });

  describe('Hosting/subprocessors section names Specula, not Sentry (TF-873)', () => {
    afterEach(async () => {
      // Reset to the suite default so a later test in this file doesn't
      // inherit a non-German locale.
      await i18n.changeLanguage('de');
    });

    it.each(['de', 'en', 'fr', 'it'])(
      'locale "%s" mentions Specula and never Sentry in the hosting/subprocessors copy',
      async (locale) => {
        await i18n.changeLanguage(locale);
        renderWithRouter(<PrivacyPage />);
        expect(screen.getAllByText(/Specula/i).length).toBeGreaterThan(0);
        expect(screen.queryByText(/Sentry/i)).not.toBeInTheDocument();
      }
    );
  });

  describe('Login section names tessera/Zitadel and Art. 6(1)(b) (EXAMCRAFT-131)', () => {
    afterEach(async () => {
      await i18n.changeLanguage('de');
    });

    it.each(['de', 'en', 'fr', 'it'])(
      'locale "%s" renders the login section and lists tessera/Zitadel as subprocessor',
      async (locale) => {
        await i18n.changeLanguage(locale);
        renderWithRouter(<PrivacyPage />);
        // Im Login-Absatz selbst prüfen: der Profilbild-Absatz nennt Art. 6 ebenfalls.
        const loginText = screen.getByText(/Talent Factory Login/);
        expect(loginText).toBeInTheDocument();
        expect(loginText.textContent).toMatch(/art\. 6.{0,20}(lit\. b|let\. b|lett\. b|\(1\)\(b\))/i);
        // Exakter Treffer: nur der Subprozessor-Eintrag, nicht der Fliesstext.
        expect(screen.getByText('tessera/Zitadel')).toBeInTheDocument();
      }
    );
  });

  describe('Profile picture section (EXAMCRAFT-185)', () => {
    afterEach(async () => {
      await i18n.changeLanguage('de');
    });

    it.each([
      ['de', 'Profilbild', 'auch bei späteren Logins kein Bild'],
      ['en', 'Profile picture', 'no picture is taken over from your sign-in provider at later logins'],
      ['fr', 'Photo de profil', "n'est plus reprise, même lors de connexions ultérieures"],
      ['it', 'Immagine del profilo', 'nemmeno ai login successivi'],
    ])('locale "%s" renders the profile picture section', async (locale, title, removal) => {
      await i18n.changeLanguage(locale);
      renderWithRouter(<PrivacyPage />);
      expect(screen.getByRole('heading', { name: title })).toBeInTheDocument();
      // EXAMCRAFT-188: a removed picture is not taken over again at login
      expect(screen.getByText(/256/)).toHaveTextContent(removal);
    });
  });
});
