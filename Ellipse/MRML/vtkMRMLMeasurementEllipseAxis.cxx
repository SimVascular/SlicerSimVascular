/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

==============================================================================*/

#include "vtkMRMLMeasurementEllipseAxis.h"

// Ellipse MRML includes
#include "vtkMRMLMarkupsEllipseNode.h"

// VTK includes
#include <vtkMath.h>
#include <vtkObjectFactory.h>

vtkStandardNewMacro(vtkMRMLMeasurementEllipseAxis);

//----------------------------------------------------------------------------
vtkMRMLMeasurementEllipseAxis::vtkMRMLMeasurementEllipseAxis()
{
  this->SetUnits("mm");
  this->SetPrintFormat("%-#4.4g%s");
}

//----------------------------------------------------------------------------
vtkMRMLMeasurementEllipseAxis::~vtkMRMLMeasurementEllipseAxis() = default;

//----------------------------------------------------------------------------
void vtkMRMLMeasurementEllipseAxis::PrintSelf(ostream& os, vtkIndent indent)
{
  Superclass::PrintSelf(os, indent);
  os << indent << "AxisControlPointIndex: " << this->AxisControlPointIndex << "\n";
}

//---------------------------------------------------------------------------
void vtkMRMLMeasurementEllipseAxis::Compute()
{
  if (!this->InputMRMLNode)
  {
    this->LastComputationResult = vtkMRMLMeasurement::InsufficientInput;
    return;
  }

  vtkMRMLMarkupsEllipseNode* ellipseNode = vtkMRMLMarkupsEllipseNode::SafeDownCast(this->InputMRMLNode);
  if (!ellipseNode)
  {
    vtkErrorMacro("Compute: Markup type not supported by this measurement: " << this->InputMRMLNode->GetClassName());
    this->ClearValue(vtkMRMLMeasurement::InsufficientInput);
    return;
  }

  if (ellipseNode->GetNumberOfDefinedControlPoints(true) <= this->AxisControlPointIndex)
  {
    vtkDebugMacro("Compute: Ellipse node does not have control point " << this->AxisControlPointIndex << " defined yet");
    this->LastComputationResult = vtkMRMLMeasurement::InsufficientInput;
    return;
  }

  double center[3] = { 0.0 };
  double axisPoint[3] = { 0.0 };
  ellipseNode->GetNthControlPointPositionWorld(0, center);
  ellipseNode->GetNthControlPointPositionWorld(this->AxisControlPointIndex, axisPoint);
  double length = sqrt(vtkMath::Distance2BetweenPoints(center, axisPoint));

  this->SetValue(length, this->GetName().c_str());
}
