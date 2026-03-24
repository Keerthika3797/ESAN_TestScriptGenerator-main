/**
 * Flow Review API client
 * Thin wrappers around the /api/flows/{flowId}/steps and /api/flows/{flowId}/review endpoints.
 */
import { apiClient } from "./client";
import type { ReviewStep, AssertConfig } from "../components/StepReviewTable";

export interface FlowStepsResponse {
  flowId: string;
  flowPath: string;
  steps: ReviewStep[];
}

export interface FlowReviewRequest {
  flowId: string;
  reviews: { step: number; assertConfig: AssertConfig }[];
}

export interface FlowReviewResponse {
  status: string;
  flowId: string;
  patchedSteps: number[];
}

export async function getFlowSteps(flowId: string): Promise<FlowStepsResponse> {
  const { data } = await apiClient.get<FlowStepsResponse>(
    `/api/flows/${encodeURIComponent(flowId)}/steps`
  );
  return data;
}

export async function saveFlowReview(
  payload: FlowReviewRequest
): Promise<FlowReviewResponse> {
  const { data } = await apiClient.post<FlowReviewResponse>(
    `/api/flows/${encodeURIComponent(payload.flowId)}/review`,
    payload
  );
  return data;
}
