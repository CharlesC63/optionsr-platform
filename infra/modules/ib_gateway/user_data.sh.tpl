#!/bin/bash
# IB Gateway bootstrap — Amazon Linux 2023.
#
# Installs IB Gateway + IBController for headless paper login, wires a
# systemd unit for auto-start, and registers a daily restart timer at
# 23:50 ET (the IBKR forced-logoff window).
#
# Real IBKR credentials are NEVER baked into the AMI or this script — they
# are pulled from Secrets Manager on first boot via the EC2 instance role.
#
# Terraform interpolation: only $${region}, $${ibkr_username_secret_arn},
# $${ibkr_password_secret_arn} are template vars (rendered by terraform).
# Every other $$VAR is plain bash, escaped with $$$ so terraform leaves it
# alone.

set -euo pipefail

dnf -y update
dnf -y install java-17-amazon-corretto-headless unzip jq awscli xvfb fontconfig

# ---------- IB Gateway install ----------
IBG_DIR=/opt/ibgateway
mkdir -p "$${IBG_DIR}"
cd "$${IBG_DIR}"

curl -fsSL -o ibgateway.sh "https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/ibgateway-stable-standalone-linux-x64.sh"
chmod +x ibgateway.sh
yes | ./ibgateway.sh -q -dir "$${IBG_DIR}/install" || true

# ---------- IBController install ----------
IBC_DIR=/opt/ibc
IBC_VERSION="3.20.0"
mkdir -p "$${IBC_DIR}"
cd "$${IBC_DIR}"
curl -fsSL -o IBCLinux.zip "https://github.com/IbcAlpha/IBC/releases/download/$${IBC_VERSION}/IBCLinux-$${IBC_VERSION}.zip"
unzip -o IBCLinux.zip
chmod +x *.sh

# ---------- Pull credentials from Secrets Manager ----------
REGION="${region}"
USERNAME=$(aws --region "$${REGION}" secretsmanager get-secret-value \
  --secret-id "${ibkr_username_secret_arn}" --query SecretString --output text)
PASSWORD=$(aws --region "$${REGION}" secretsmanager get-secret-value \
  --secret-id "${ibkr_password_secret_arn}" --query SecretString --output text)

# IBController config — paper port 4002.
cat > "$${IBC_DIR}/config.ini" <<EOF
IbLoginId=$${USERNAME}
IbPassword=$${PASSWORD}
TradingMode=paper
IbDir=$${IBG_DIR}/install
OverrideTwsApiPort=4002
ReadOnlyApi=no
AcceptIncomingConnectionAction=accept
AllowBlindTrading=yes
DismissPasswordExpiryWarning=yes
DismissNSEComplianceNotice=yes
ClosedownAt=23:50
AutoRestartTime=
EOF
chmod 600 "$${IBC_DIR}/config.ini"
chown root:root "$${IBC_DIR}/config.ini"

# ---------- systemd unit ----------
cat > /etc/systemd/system/ibgateway.service <<'EOF'
[Unit]
Description=IB Gateway (headless via IBController)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
Environment=DISPLAY=:99
ExecStartPre=/usr/bin/Xvfb :99 -screen 0 1024x768x16
ExecStart=/opt/ibc/scripts/ibcstart.sh 1030 -g --tws-path=/opt/ibgateway/install --ibc-path=/opt/ibc --ibc-ini=/opt/ibc/config.ini --mode=paper
Restart=always
RestartSec=30
StandardOutput=append:/var/log/ibgateway.log
StandardError=append:/var/log/ibgateway.log

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable ibgateway.service
systemctl start ibgateway.service

# ---------- Daily restart timer (23:50 ET ≈ 03:50 UTC during EDT) ----------
cat > /etc/systemd/system/ibgateway-restart.service <<'EOF'
[Unit]
Description=Daily IB Gateway restart (IBKR forced-logoff window)

[Service]
Type=oneshot
ExecStart=/bin/systemctl restart ibgateway.service
EOF

cat > /etc/systemd/system/ibgateway-restart.timer <<'EOF'
[Unit]
Description=Daily IB Gateway restart at 03:50 UTC

[Timer]
OnCalendar=*-*-* 03:50:00
Persistent=true

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now ibgateway-restart.timer

# ---------- CloudWatch agent for log shipping ----------
dnf -y install amazon-cloudwatch-agent
cat > /opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json <<'EOF'
{
  "logs": {
    "logs_collected": {
      "files": {
        "collect_list": [
          {
            "file_path": "/var/log/ibgateway.log",
            "log_group_name": "/optionsr/prod/ib-gateway",
            "log_stream_name": "{instance_id}",
            "retention_in_days": 30
          }
        ]
      }
    }
  }
}
EOF
/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl \
  -a fetch-config -m ec2 -s -c file:/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json
