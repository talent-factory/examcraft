/**
 * Smoke tests for the Studi-Liste (TF-336 G3).
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter } from "react-router-dom";
import { ThemeProvider, createTheme } from "@mui/material/styles";

import AuswertungenStudierende from "../AuswertungenStudierende";
import { StudentsService } from "../../services/studentsService";
import { StudentClassesService } from "../../services/studentClassesService";
jest.mock("../../api/apiClient");

jest.mock("../../services/studentsService");
jest.mock("../../services/studentClassesService");

const mockedStudents = StudentsService as jest.Mocked<typeof StudentsService>;
const mockedClasses = StudentClassesService as jest.Mocked<
  typeof StudentClassesService
>;

const theme = createTheme();
const Wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <ThemeProvider theme={theme}>
    <MemoryRouter>{children}</MemoryRouter>
  </ThemeProvider>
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
