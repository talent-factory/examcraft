import React, { useState } from "react";
import {
  Alert,
  Box,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Button,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from "@mui/material";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { competencyFrameworksApi } from "../../api/competencyFrameworksApi";
import type {
  CompetencyFramework,
  CoverageStatus,
  LnDistribution,
} from "../../types/competencyFramework";

interface Props {
  framework: CompetencyFramework | null;
  onClose: () => void;
}

const LN_KEYS = ["1", "2", "3", "4"] as const;

// A zero is the point of the report (a gap), so it is highlighted, not hidden —
// except in the «unassigned» row, where zero is the desired state.
const Count: React.FC<{ n: number; highlightZero?: boolean }> = ({
  n,
  highlightZero = true,
}) => (
  <Typography
    variant="body2"
    component="span"
    color={highlightZero && n === 0 ? "error.main" : "text.primary"}
    fontWeight={highlightZero && n === 0 ? 600 : 400}
  >
    {n}
  </Typography>
);

const DistributionCells: React.FC<{
  dist: LnDistribution;
  highlightZero?: boolean;
}> = ({ dist, highlightZero = true }) => (
  <>
    {LN_KEYS.map((k) => (
      <TableCell key={k} align="right">
        <Count n={dist.by_ln[k]} highlightZero={highlightZero} />
      </TableCell>
    ))}
    <TableCell align="right">{dist.unspecified}</TableCell>
    <TableCell align="right">
      <Count n={dist.total} highlightZero={highlightZero} />
    </TableCell>
  </>
);

const CompetencyCoverageDialog: React.FC<Props> = ({ framework, onClose }) => {
  const { t } = useTranslation();
  const [status, setStatus] = useState<CoverageStatus>("approved");
  const id = framework?.id;
  const query = useQuery({
    queryKey: ["competency-framework-coverage", id, status],
    queryFn: () => competencyFrameworksApi.getCoverage(id as number, status),
    enabled: id !== undefined,
  });

  return (
    <Dialog open={framework !== null} onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>
        {t("competencyFrameworks.coverage.title", {
          name: framework?.name ?? "",
        })}
      </DialogTitle>
      <DialogContent>
        <ToggleButtonGroup
          size="small"
          exclusive
          value={status}
          onChange={(_, v: CoverageStatus | null) => v && setStatus(v)}
          sx={{ mb: 2 }}
        >
          <ToggleButton value="approved">
            {t("competencyFrameworks.coverage.pool")}
          </ToggleButton>
          <ToggleButton value="all">
            {t("competencyFrameworks.coverage.all")}
          </ToggleButton>
        </ToggleButtonGroup>

        {query.isLoading ? (
          <Box sx={{ display: "flex", justifyContent: "center", py: 4 }}>
            <CircularProgress />
          </Box>
        ) : query.isError ? (
          <Alert severity="error">
            {t("competencyFrameworks.coverage.err")}
          </Alert>
        ) : query.data && query.data.competencies.length === 0 ? (
          <Alert severity="info">
            {t("competencyFrameworks.coverage.empty")}
          </Alert>
        ) : query.data ? (
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>{t("competencyFrameworks.coverage.hk")}</TableCell>
                {LN_KEYS.map((k) => (
                  <TableCell key={k} align="right">{`LN ${k}`}</TableCell>
                ))}
                <TableCell align="right">
                  {t("competencyFrameworks.coverage.unspec")}
                </TableCell>
                <TableCell align="right">
                  {t("competencyFrameworks.coverage.total")}
                </TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {query.data.competencies.map((c) => (
                <TableRow key={c.id}>
                  <TableCell>{`${c.code} ${c.title}`}</TableCell>
                  <DistributionCells dist={c} />
                </TableRow>
              ))}
              <TableRow>
                <TableCell sx={{ fontStyle: "italic" }}>
                  {t("competencyFrameworks.coverage.unassigned")}
                </TableCell>
                <DistributionCells
                  dist={query.data.unassigned}
                  highlightZero={false}
                />
              </TableRow>
            </TableBody>
          </Table>
        ) : null}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>
          {t("competencyFrameworks.coverage.close")}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

export default CompetencyCoverageDialog;
