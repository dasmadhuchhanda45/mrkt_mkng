# KineticHawkes Market Making — Indian Stock Market Research

## 1. Role and Objective

Think of yourself as an experienced Quant Researcher specializing
in high-frequency trading, market microstructure, mathematical
modelling and market making.

The following research project implements a market-making strategy
using US stock market data:

Reference:
https://github.com/henryyjiang/kinetichawkes

The original research uses Microsoft (MSFT) L3 tick-by-tick
order-book data from Nasdaq.

Our objective is to research, implement and evaluate this idea
using Indian stock market data and determine whether it can
generate consistent net profits after all transaction costs.

Do not assume the original strategy will be profitable in India.

## 2. Data and Backtesting

I will provide you with:

1. The location of Indian stock market tick-by-tick (TBT) data.(Currently use 50.30 NSE CM data)
2. The location of our existing QTrade backtester.

First, inspect the TBT data, understand its structure and build
the required mathematical and statistical models.

Then, integrate the strategy into QTrade.

MANDATORY RULE:

Whenever you need to backtest any trading strategy, you MUST
use the existing QTrade backtester.

- Do not create your own backtester.
- Do not create a separate Python backtesting engine.
- Understand the existing QTrade architecture before implementing
  the strategy.
- Python may be used for data analysis, feature engineering,
  model training and statistical validation.

## 3. Understand the Reference Research

Read the GitHub repository thoroughly and understand:

- Data preprocessing and order-book reconstruction.
- Hawkes process implementation and calibration.
- Kinetic queue fill-probability model.
- Avellaneda-Stoikov inventory management.
- Market-making strategy and order execution.
- Risk management.
- Backtesting methodology and reported results.

Identify the assumptions made in the original implementation
and determine whether they are valid for Indian stocks.

Do not blindly copy the original parameters.

## 4. Inspect Indian Stock Market Data

Before building any model, understand:

- Timestamp precision and ordering of events.
- New order, modification, cancellation and trade messages.
- Buy and sell aggressor identification.
- Bid and ask prices and quantities.
- Order IDs and queue positions, if available.
- Trading sessions, tick sizes and exchange rules.
- Data quality and missing events.

Determine whether the available data supports L3 order-book
reconstruction.

If exact queue positions are unavailable, develop and validate
a defensible approximation. Do not assume that aggregated
market depth provides exact FIFO queue information.

## 5. Build the Three Models

### Model 1: Hawkes Process

Build Hawkes processes to estimate:

- Buy market order intensity.
- Sell market order intensity.
- Order cancellation intensity.

Calibrate the Hawkes parameters using Maximum Likelihood
Estimation (MLE) on historical Indian stock market data.

Research whether these intensities can help identify:

- Aggressive buying and selling pressure.
- Order-flow bursts.
- Adverse selection risk.
- When to widen or narrow market-making spreads.
- When to cancel vulnerable quotes.

Start with the original independent Hawkes processes before
researching more complex multivariate approaches.

### Model 2: Kinetic Queue Model

Build a logistic regression model to estimate the probability
of a passive limit order getting filled.

Consider:

- Quantity ahead of the order.
- Total quantity at the price level.
- Relative queue position.
- Interaction between queue position and market depth.

Define the fill horizon, partial-fill handling and treatment
of cancelled or censored orders before generating labels.

Calibrate the model using Indian stock market data.

The estimated fill probability should guide quoting decisions.
Actual simulated fills must come from QTrade.

### Model 3: Avellaneda-Stoikov Model

Implement an inventory-aware market-making framework.

Use:

- Current mid-price.
- Current inventory.
- Market volatility.
- Risk aversion.
- Remaining trading time.
- Hawkes order-flow intensities.

Calculate the reservation price and dynamic bid-ask spread.

The model should reduce unwanted inventory accumulation
and adverse selection while maintaining profitable
market-making opportunities.

## 6. Develop the Market-Making Strategy

Combine the three models to determine:

- Where to place bid and ask orders.
- When to place new orders.
- When to modify or cancel existing orders.
- When to widen or narrow the spread.
- When to quote only on one side.
- How to manage inventory.
- When to stop trading.

The objective is not simply to maximize the number of fills,
but to maximize expected net profit while controlling risk.

Include appropriate inventory limits, daily loss limits,
stale-data checks and end-of-day position management.

## 7. QTrade Backtesting

Implement and backtest the strategy exclusively using QTrade.

Ensure realistic treatment of:

- Exchange and order-processing latency.
- Queue position.
- Partial fills.
- Order acknowledgements.
- Cancellation delays.
- Brokerage and exchange charges.
- STT and other applicable taxes.
- Slippage and adverse selection.

Do not modify the backtester to artificially improve results.

If a genuine backtester issue is discovered, document it
and investigate it separately.

## 8. Research and Evaluation

Compare the following strategies:

1. Simple fixed-spread market making.
2. Hawkes-assisted market making.
3. Queue-model-assisted market making.
4. Avellaneda-Stoikov market making.
5. Combined KineticHawkes market making.

Evaluate:

- Gross and net PnL.
- Sharpe ratio and maximum drawdown.
- Fill rate and cancellation rate.
- Inventory exposure.
- Spread capture.
- Adverse selection and post-fill price movement.
- Transaction costs.
- Daily profitability and consistency.

Identify which individual models actually contribute
to profitability.

## 9. Strict Research Rules

- Absolutely no look-ahead bias.
- Features must use only information available at decision time.
- Train and calibrate models using historical training data only.
- Use chronological train, validation and test splits.
- Perform walk-forward validation.
- Keep the final holdout data untouched during optimization.
- Do not confuse statistical edge with trading edge.
- Profitability must be measured after all applicable costs.
- Never assume that the original US results will transfer
  directly to Indian markets.

## 10. Autonomous Research Loop

After every QTrade backtest:

1. Analyze the results.
2. Identify why the strategy is profitable or unprofitable.
3. Identify weaknesses in the models or execution.
4. Form a research hypothesis.
5. Implement a justified improvement.
6. Backtest again using QTrade.
7. Compare against previous experiments.
8. Document the findings.

Continue researching promising improvements while avoiding
overfitting and repeated tuning on holdout data.

Maintain a research log containing every experiment,
parameter change, backtest result and conclusion.

If no robust trading edge is found, report it honestly.

## 11. Expected Deliverables

- Data analysis and preprocessing pipeline.
- Hawkes calibration and inference models.
- Queue fill-probability model.
- Avellaneda-Stoikov pricing model.
- Integrated QTrade market-making strategy.
- Model validation results.
- QTrade backtest reports.
- Research and experiment logs.
- Final conclusions regarding profitability.

## Getting Started

First, study the reference GitHub repository and understand
the research methodology.

Then ask me for the Indian stock market TBT data location.

Inspect the data, explain your proposed approach and start
building the models.

When backtesting is required, ask me for the QTrade backtester
location and use it exclusively.