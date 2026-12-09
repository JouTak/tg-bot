CREATE DATABASE IF NOT EXISTS itmocraft_tg_bot CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE itmocraft_tg_bot;

CREATE TABLE IF NOT EXISTS users (
  tg_id              BIGINT        NOT NULL PRIMARY KEY,
  nc_login           VARCHAR(100)  NOT NULL,
  nc_auth_login      VARCHAR(255)  NULL,
  nc_email           VARCHAR(255)  NULL,
  nc_time_zone       INT           NOT NULL DEFAULT 3,
  nc_timezone        VARCHAR(64)   NULL,
  timezone_override  VARCHAR(64)   NULL,
  nc_token           VARCHAR(100)  NULL,
  is_admin           BOOLEAN       DEFAULT FALSE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS tasks (
  card_id           INT             NOT NULL PRIMARY KEY,
  title             VARCHAR(255)    NOT NULL,
  description       TEXT            NOT NULL,
  board_id          INT             NOT NULL,
  board_title       VARCHAR(100)    NOT NULL,
  stack_id          INT             NOT NULL,
  stack_title       VARCHAR(100)    NOT NULL,
  duedate           DATETIME        NULL,
  created_at        TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
  etag              VARCHAR(255)    DEFAULT NULL,
  prev_stack_id     INT             DEFAULT NULL,
  prev_stack_title  VARCHAR(100)    DEFAULT NULL,
  next_stack_id     INT             DEFAULT NULL,
  next_stack_title  VARCHAR(100)    DEFAULT NULL,
  done              TIMESTAMP       DEFAULT NULL
) ENGINE=InnoDB
  DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS task_assignees (
  card_id INT NOT NULL,
  nc_login VARCHAR(100) NOT NULL,
  PRIMARY KEY(card_id, nc_login)
)ENGINE=InnoDB
  DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS task_stats (
  card_id BIGINT PRIMARY KEY,
  comments_count INT NOT NULL DEFAULT 0,
  attachments_count INT NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS deadline_reminders (
  card_id BIGINT NOT NULL,
  login   VARCHAR(100) NOT NULL,
  stage   VARCHAR(32)  NOT NULL,
  sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (card_id, login, stage)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS board_log_topics (
  board_id         INT NOT NULL PRIMARY KEY,
  message_thread_id BIGINT NOT NULL,
  created_at       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB
  DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS task_labels (
  card_id INT NOT NULL PRIMARY KEY,
  label VARCHAR(100) NOT NULL,
  PRIMARY KEY (card_id, label)
) ENGINE=InnoDB
  DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS chat_configs (
    id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    chat_id            INT          NOT NULL,
    enabled            BOOLEAN      NOT NULL DEFAULT TRUE,
    mode               VARCHAR(20)  NOT NULL DEFAULT 'boards',

    target_board_id    INT          NULL,
    tags               JSON         NULL,

    board_blacklist    JSON         NULL,

    meta               JSON         NULL,

    created_at         TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at         TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
                                    ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (id),
    UNIQUE KEY uq_chat_configs_chat_id (chat_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;