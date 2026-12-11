/** Wire contract: app.routes.github response models, docs/contracts/api-v1.json. */
export interface GitHubConnectionStatus {
  connected: boolean;
  login: string | null;
}

export interface ConnectedGitHubRepository {
  full_name: string;
  default_branch: string;
  private: boolean;
}

export interface GitHubRepositoriesResponse {
  repositories: ConnectedGitHubRepository[];
  page: number;
  has_more: boolean;
}
