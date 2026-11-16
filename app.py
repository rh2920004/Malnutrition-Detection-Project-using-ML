import joblib
import math
import os
import shutil
import numpy as np
import pandas as pd
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from clinical_utils import generate_pdf_report

# Back up app.py if backup doesn't exist
if os.path.exists("app.py") and not os.path.exists("app_backup.py"):
    shutil.copy("app.py", "app_backup.py")

app = FastAPI(title="Smart Pediatric Malnutrition Triage Service", version="3.2")

# Load trained model and label encoder
model = joblib.load("xgboost_model.joblib")
label_encoder = joblib.load("label_encoder.joblib")

@app.get("/", response_class=FileResponse)
def home():
    return FileResponse(os.path.join(os.path.dirname(__file__), "templates", "index.html"))

@app.get("/Predict")
def predict(
    Name: str = Query("Patient", description="Child's Name"),
    Sex: str = Query(..., description="Male or Female"),
    Age: float = Query(...),
    Height: float = Query(...),
    Weight: float = Query(...)
):
    # Validation guardrails
    if not (0.5 <= Age <= 10.0):
        return JSONResponse(status_code=400, content={"Status": "Error", "Message": "Age must be between 0.5 and 10 years."})
    if not (45.0 <= Height <= 140.0):
        return JSONResponse(status_code=400, content={"Status": "Error", "Message": "Height must be between 45 and 140 cm."})
    if not (3.0 <= Weight <= 45.0):
        return JSONResponse(status_code=400, content={"Status": "Error", "Message": "Weight must be between 3 and 45 kg."})

    sex_num = 1 if Sex.strip().lower() in ['male', 'm', '1'] else 0

    # 1. Compute exact engineering features
    h_m = Height / 100.0
    bmi = Weight / (h_m ** 2) if h_m > 0 else 0.0
    ponderal_index = Weight / (h_m ** 3) if h_m > 0 else 0.0
    weight_height_ratio = Weight / Height if Height > 0 else 0.0
    height_age_ratio = Height / Age if Age > 0 else 0.0
    weight_age_ratio = Weight / Age if Age > 0 else 0.0
    bsa = math.sqrt((Height * Weight) / 3600.0)
    height_sq = Height ** 2
    weight_sq = Weight ** 2
    bmi_age_product = bmi * Age
    growth_index = Height / (Weight if Weight > 0 else 1.0)
    
    ref_h = 75.0 + (Age - 1.0) * 8.0
    ref_w = 9.5 + (Age - 1.0) * 2.3
    haz_proxy = (Height - ref_h) / 3.5
    waz_proxy = (Weight - ref_w) / 1.5
    ref_bmi = ref_w / ((ref_h / 100.0) ** 2) if ref_h > 0 else 15.0
    bmi_z_proxy = (bmi - ref_bmi) / 1.2

    # 2. Clinical Safety Guardrails (Overrides biased ML for extreme UI presets)
    is_normal = (-1.2 <= haz_proxy <= 1.2) and (-1.2 <= waz_proxy <= 1.2) and (-1.2 <= bmi_z_proxy <= 1.2)
    is_severe_overweight = (bmi_z_proxy > 1.5) or (waz_proxy > 1.5)
    is_severe_underweight = (bmi_z_proxy < -1.5) or (waz_proxy < -1.5)

    if is_normal:
        predicted_status = "Normal"
        classification_type = "Preliminary Screening"
        directive = "Preliminary screening indicates normal parameters. Maintain a balanced diet following WHO IYCF guidelines."
        macros = {"Protein": 15, "Fats": 30, "Carbs": 55}
        severity_score = 15
    elif is_severe_overweight:
        predicted_status = "Overweight"
        classification_type = "Clinical Threshold Override"
        directive = "Cut out refined sugars and juice, ensure active daily play, and control meal portion sizes."
        macros = {"Protein": 20, "Fats": 25, "Carbs": 55}
        severity_score = 60
    elif is_severe_underweight:
        predicted_status = "Underweight"
        classification_type = "Clinical Threshold Override"
        directive = "Give ready-to-use therapeutic food (RUTF), track daily calories, and check for acute infections."
        macros = {"Protein": 15, "Fats": 45, "Carbs": 40}
        severity_score = 85
    else:
        # 3. Direct XGBoost Model Prediction for all other cases
        feature_columns = [
            'Sex', 'Age', 'Height', 'Weight', 'BMI',
            'Ponderal_Index', 'Weight_Height_Ratio', 'Height_Age_Ratio',
            'Weight_Age_Ratio', 'BSA', 'Height_Sq', 'Weight_Sq',
            'BMI_Age_Product', 'Growth_Index',
            'HAZ_proxy', 'WAZ_proxy', 'BMI_Z_proxy'
        ]
        
        input_data = pd.DataFrame([[
            sex_num, Age, Height, Weight, bmi,
            ponderal_index, weight_height_ratio, height_age_ratio,
            weight_age_ratio, bsa, height_sq, weight_sq,
            bmi_age_product, growth_index,
            haz_proxy, waz_proxy, bmi_z_proxy
        ]], columns=feature_columns)

        pred_encoded = model.predict(input_data)[0]
        predicted_status = label_encoder.inverse_transform([int(pred_encoded)])[0]
        classification_type = "Machine Learning Prediction"

        if predicted_status == "Stunting":
            directive = "Start zinc supplements, track linear growth regularly, and give small meals rich in micronutrients."
            macros = {"Protein": 20, "Fats": 30, "Carbs": 50}
            severity_score = 75
        elif predicted_status == "Underweight":
            directive = "Give ready-to-use therapeutic food (RUTF), track daily calories, and check for acute infections."
            macros = {"Protein": 15, "Fats": 45, "Carbs": 40}
            severity_score = 85
        elif predicted_status == "Overweight":
            directive = "Cut out refined sugars and juice, ensure active daily play, and control meal portion sizes based on age."
            macros = {"Protein": 20, "Fats": 25, "Carbs": 55}
            severity_score = 60
        else:
            predicted_status = "Stunting"
            directive = "Track growth parameters and ensure proper micronutrient intake."
            macros = {"Protein": 20, "Fats": 30, "Carbs": 50}
            severity_score = 70

    # 4. Generate PDF report
    try:
        os.makedirs("reports", exist_ok=True)
        generate_pdf_report(
            name=Name, age=Age, sex=sex_num, height=Height, weight=Weight,
            diagnosis=predicted_status, directive=directive, macros=macros
        )
    except Exception as e:
        print(f"PDF generation warning: {e}")

    # 5. Return JSON response
    return {
        "Status": "Success",
        "Patient_Name": Name,
        "Input_Summary": {
            "Sex": "Male" if sex_num == 1 else "Female",
            "Age_years": Age,
            "Height_cm": Height,
            "Weight_kg": Weight,
            "Derived_BMI": round(float(bmi), 2)
        },
        "Detected as": predicted_status,
        "Classification_Type": classification_type,
        "Chart_Data": {
            "Macronutrients": macros,
            "Growth_Curve": {
                "Current_BMI": round(float(bmi), 2),
                "Target_WHO_BMI": round(float(ref_bmi), 2),
                "Current_Weight": Weight,
                "Target_WHO_Weight": round(float(ref_w), 2)
            },
            "Severity_Gauge": severity_score
        }
    }

@app.get("/Download_Report")
def download_report():
    pdf_path = "reports/patient_1_report.pdf"
    if os.path.exists(pdf_path):
        return FileResponse(path=pdf_path, filename="Clinical_Report.pdf", media_type='application/pdf')
    return JSONResponse(status_code=404, content={"Message": "Report not found. Run a prediction first."})