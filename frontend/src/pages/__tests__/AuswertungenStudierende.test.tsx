/**
 * Smoke tests for the Studi-Liste (TF-336 G3).
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ThemeProvider, createTheme } from "@mui/material/styles";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ApiError } from "../../services/submissionsService";
import { savePendingErasure } from "../../components/students/pendingErasure";
import AuswertungenStudierende from "../AuswertungenStudierende";
import { StudentsService } from "../../services/studentsService";
import { StudentClassesService } from "../../services/studentClassesService";
jest.mock("../../contexts/AuthContext", () => ({
  useAuth: () => ({ user: { id: 9 }, login: jest.fn() }),
}));
jest.mock("../../api/apiClient");

jest.mock("../../services/studentsService");
jest.mock("../../services/studentClassesService");

const mockedStudents = StudentsService as jest.Mocked<typeof StudentsService>;
const mockedClasses = StudentClassesService as jest.Mocked<
  typeof StudentClassesService
>;

const theme = createTheme();
const queryClient = new QueryClient();
const Wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <QueryClientProvider client={queryClient}>
    <ThemeProvider theme={theme}>
      <MemoryRouter>{children}</MemoryRouter>
    </ThemeProvider>
  </QueryClientProvider>
);

// The page debounces loading with a setTimeout. On real timers that delay races
// the findBy* timeout, so a stalled CI runner fails the test (EXAMCRAFT-363).
// With fake timers findBy* advances the clock itself.
beforeEach(() => {
  jest.useFakeTimers();
  jest.clearAllMocks();
  mockedClasses.list.mockResolvedValue({ items: [], total: 0 });
});

afterEach(() => {
  jest.runOnlyPendingTimers();
  jest.useRealTimers();
});

describe("AuswertungenStudierende", () => {
  it("renders the table with students", async () => {
    mockedStudents.list.mockResolvedValue({
      items: [
        {
          id: 1,
          external_id: "anna@example.org",
          display_name: "Anna B.",
          submission_count: 2,
          avg_percentage: 85.5,
          classes: [{ class_id: 1, class_name: "INF-23a" }],
        },
        {
          id: 2,
          external_id: "bruno@example.org",
          display_name: null,
          submission_count: 0,
          avg_percentage: null,
          classes: [],
        },
      ],
      total: 2,
      limit: 200,
      offset: 0,
    });

    render(
      <Wrapper>
        <AuswertungenStudierende />
      </Wrapper>,
    );

    await screen.findByTestId("studi-table");
    expect(screen.getByTestId("studi-1")).toHaveTextContent("anna@example.org");
    expect(screen.getByTestId("studi-1")).toHaveTextContent("Anna B.");
    expect(screen.getByTestId("studi-2")).toHaveTextContent(
      "bruno@example.org",
    );
  });

  // The second case leaves the search unchanged, so only the reload key loads.
  it.each(["xyz", "lea@example.org"])(
    "creates a student and shows the new row after a search for %s",
    async (term) => {
      const page = { total: 0, limit: 200, offset: 0 };
      mockedStudents.list.mockResolvedValue({ ...page, items: [] });
      mockedStudents.create.mockResolvedValue({
        id: 9,
        external_id: "lea@example.org",
        display_name: null,
        classes: [],
      });
      render(
        <Wrapper>
          <AuswertungenStudierende />
        </Wrapper>,
      );
      await screen.findByRole("alert");
      fireEvent.change(screen.getByTestId("studi-search"), {
        target: { value: term },
      });
      await waitFor(() =>
        expect(mockedStudents.list).toHaveBeenLastCalledWith(
          expect.objectContaining({ search: term }),
        ),
      );

      fireEvent.click(screen.getByTestId("studi-create"));
      fireEvent.change(screen.getByTestId("create-student-external-id"), {
        target: { value: "lea@example.org" },
      });
      mockedStudents.list.mockResolvedValue({
        ...page,
        total: 1,
        items: [
          {
            id: 9,
            external_id: "lea@example.org",
            display_name: null,
            submission_count: 0,
            avg_percentage: null,
            classes: [],
          },
        ],
      });
      fireEvent.click(screen.getByTestId("create-student-submit"));

      expect(await screen.findByTestId("studi-9")).toHaveTextContent(
        "lea@example.org",
      );
      expect(screen.getByTestId("studi-search")).toHaveValue("lea@example.org");
      expect(mockedStudents.list).toHaveBeenLastCalledWith(
        expect.objectContaining({
          search: "lea@example.org",
          classId: undefined,
        }),
      );
    },
  );

  it("corrects and deletes a row without opening the detail page", async () => {
    const lea = {
      id: 3,
      external_id: "lae@example.org",
      display_name: null,
      submission_count: 2,
      avg_percentage: 85.5,
      classes: [],
    };
    mockedStudents.list.mockResolvedValue({
      items: [lea, { ...lea, id: 4, external_id: "max@example.org" }],
      total: 2,
      limit: 200,
      offset: 0,
    });
    mockedStudents.update.mockResolvedValue({
      id: 3,
      external_id: "lea@example.org",
      display_name: null,
      classes: [],
    });
    mockedStudents.delete.mockResolvedValue(undefined);
    // What the portfolio pages have cached about students.
    const cachedKeys = [
      ["portfolioStudents", ""],
      ["portfolioAssessments", {}],
      ["portfolioAssessment", "a-1"],
    ];
    const fillCache = () =>
      cachedKeys.forEach((key) => queryClient.setQueryData(key, []));
    const staleKeys = () =>
      cachedKeys.filter((key) => queryClient.getQueryState(key)?.isInvalidated);
    fillCache();
    render(
      <QueryClientProvider client={queryClient}>
        <ThemeProvider theme={theme}>
          <MemoryRouter initialEntries={["/"]}>
            <Routes>
              <Route path="/" element={<AuswertungenStudierende />} />
              <Route path="*" element={<div data-testid="detail-page" />} />
            </Routes>
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>,
    );

    fireEvent.click(await screen.findByTestId("studi-edit-3"));
    fireEvent.change(screen.getByTestId("edit-student-external-id"), {
      target: { value: "lea@example.org" },
    });
    fireEvent.click(screen.getByTestId("edit-student-submit"));
    await waitFor(() =>
      expect(screen.getByTestId("studi-3")).toHaveTextContent(
        "lea@example.org",
      ),
    );

    expect(screen.getByTestId("studi-3")).toHaveTextContent("85.5%");
    expect(staleKeys()).toEqual(cachedKeys);
    fillCache();
    expect(staleKeys()).toEqual([]);

    fireEvent.click(screen.getByTestId("studi-delete-3"));
    fireEvent.click(screen.getByTestId("delete-student-confirm"));
    await waitFor(() =>
      expect(screen.queryByTestId("studi-3")).not.toBeInTheDocument(),
    );
    expect(mockedStudents.delete).toHaveBeenCalledWith(3);
    expect(staleKeys()).toEqual(cachedKeys);
    expect(screen.getByTestId("studi-4")).toBeInTheDocument();
    expect(screen.queryByTestId("detail-page")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("studi-former-name"));
    expect(screen.getByTestId("former-name-input")).toBeInTheDocument();
  });

  it("shows only the error when loading fails", async () => {
    mockedStudents.list.mockRejectedValue(new Error("boom"));

    render(
      <Wrapper>
        <AuswertungenStudierende />
      </Wrapper>,
    );

    // Exactly one alert: the hint to add students would be misleading here.
    expect(await screen.findByRole("alert")).not.toHaveTextContent(
      "Keine Studierenden gefunden",
    );
  });

  it("renders the empty state when no students match", async () => {
    mockedStudents.list.mockResolvedValue({
      items: [],
      total: 0,
      limit: 200,
      offset: 0,
    });

    render(
      <Wrapper>
        <AuswertungenStudierende />
      </Wrapper>,
    );

    await screen.findByRole("alert");
    expect(screen.getByRole("alert")).toHaveTextContent(/keine|no/i);
  });
});

// EXAMCRAFT-410
describe("Löschen samt allen Daten", () => {
  const lea = {
    id: 5,
    external_id: "lea@x.ch",
    display_name: "Lea",
    submission_count: 3,
    avg_percentage: 80,
    classes: [],
  };
  const renderPage = () =>
    render(
      <Wrapper>
        <AuswertungenStudierende />
      </Wrapper>,
    );

  beforeEach(() => {
    sessionStorage.clear();
    mockedStudents.list.mockResolvedValue({
      items: [lea],
      total: 1,
      limit: 200,
      offset: 0,
    });
    mockedStudents.getErasurePreview.mockResolvedValue({
      ...lea,
      results: 3,
      assessments: 0,
      documents: 0,
    } as never);
  });

  it("führt vom gesperrten Löschen zur Löschung und entfernt die Zeile", async () => {
    mockedStudents.delete.mockRejectedValue(
      new ApiError({
        kind: "http",
        status: 409,
        errorCode: "students_delete_blocked",
        errorParams: { results: 3, assessments: 0 },
      } as never),
    );
    mockedStudents.erase.mockResolvedValue(undefined);
    renderPage();
    fireEvent.click(await screen.findByTestId("studi-delete-5"));
    fireEvent.click(await screen.findByTestId("delete-student-confirm"));
    fireEvent.click(await screen.findByTestId("delete-student-erase"));
    fireEvent.change(await screen.findByTestId("erase-student-identifier"), {
      target: { value: "lea@x.ch" },
    });
    fireEvent.click(screen.getByTestId("erase-student-retention"));
    fireEvent.click(screen.getByTestId("erase-student-submit"));
    await waitFor(() =>
      expect(screen.queryByTestId("studi-5")).not.toBeInTheDocument(),
    );
    expect(mockedStudents.erase).toHaveBeenCalledWith(5, "lea@x.ch");
  });

  it("öffnet den Dialog nach der Anmeldung wieder", async () => {
    savePendingErasure(5, 9);
    renderPage();
    expect(
      await screen.findByTestId("erase-student-counts"),
    ).toBeInTheDocument();
    expect(mockedStudents.getErasurePreview).toHaveBeenCalledWith(5);
  });
});
